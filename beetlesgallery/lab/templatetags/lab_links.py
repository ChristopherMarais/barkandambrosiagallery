"""The lab's sample on the page of an image, and the images on the page of a vial (lab/links.py)."""
from django import template

from beetlesgallery.beetles_app.areas import TAXONOMY_BROWSE, has_area

from .. import links, shown
from .lab_names import species

register = template.Library()

MOST_IMAGES = 24   # as many as "Other images of this specimen" shows


@register.inclusion_tag("lab/includes/sample_of_image.html", takes_context=True)
def sample_of_image(context, image):
    """
    On the page of an image: the sample it is of. Nothing at all when there is none, or none this person may know about.
    The database is asked only for a person who may browse samples, and only when the specimen ID is a number of the lab.
    """
    user, number = context["request"].user, links.read(image.depicts_specimen)
    samples = links.samples_with([number], user) if number else []
    if not samples:
        return {}
    entries = {sample.pk: sample.current and sample.current.taxon for sample in samples}
    sample = next((one for one in samples if links.same(image.taxon, entries[one.pk])), samples[0])   # the beetle of the image
    vial, event = sample.vial, sample.vial.event
    names = {species(one.current): one.current for one in samples}   # each once
    names.pop(species(sample.current))
    said = (("Place", shown.place(event)), ("Collected", shown.day(event.eventDate)), ("Collected by", event.recordedBy),
            ("Host or other species", vial.associatedTaxa))
    return {
        "sample": sample, "is_vial": number[0] == links.VIAL, "others": names.values(), "said": [row for row in said if row[1]],
        "is_different": links.compare(image.taxon, entries.values()) == links.DIFFERENT, "here": image.taxon,
        "at_lab": {entry.pk: entry for entry in entries.values() if entry}.values(), "link": has_area(user, TAXONOMY_BROWSE),
    }


@register.inclusion_tag("lab/includes/images_of_sample.html", takes_context=True)
def images_of_samples(context, beetles):
    """
    On the page of a vial or a record (`beetles` in lab/vial.html): its images, as far as this person may see them. Also when
    the vial is empty: the images that still have its number are to be corrected.
    """
    request, samples = context["request"], [beetle["sample"] for beetle in beetles]
    found = links.images_of(samples, request.user) if samples else links.images_of_vial(context["vial"].number, request.user)
    images = list(found.select_related("image_asset", "taxon").order_by("image_asset", "id").distinct("image_asset"))   # one with two beetles once
    shown_here = len(images) if request.GET.get("images") == "all" else MOST_IMAGES
    return {"images": images[:shown_here], "more": len(images) - shown_here}
