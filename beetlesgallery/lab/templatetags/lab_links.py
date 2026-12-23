"""The lab's sample on the page of an image, and the images on the page of a sample (lab/links.py)."""
from django import template
from django.utils.html import format_html

from .. import links, shown
from ..views import is_public

register = template.Library()

MOST_IMAGES = 24   # as many as "Other images of this specimen" shows


@register.filter
def lab_name(name):
    """A name in its two parts, as shown.species gives it, with genus and species in italics."""
    italic, rest = name
    if italic:
        return format_html("<i>{}</i> {}", italic, rest) if rest else format_html("<i>{}</i>", italic)
    return rest or "No species"


def names_of(samples):
    """The names of these samples, each once."""
    return list(dict.fromkeys(map(shown.species, samples)))


@register.inclusion_tag("lab/includes/sample_of_image.html", takes_context=True)
def sample_of_image(context, image):
    """
    On the page of an image: the sample it is of. Nothing at all when there is none, or none this person may know about.
    The database is asked only for a person who may browse samples, and only when the specimen ID is a number of the lab.
    """
    number = links.read(image.depicts_specimen)
    samples = list(links.samples_with([number], context["request"].user)) if number else []
    if not samples:
        return {}
    names, comparison = [links.name_at_lab(one) for one in samples], links.Comparison()
    match = comparison.match(image.taxon, names)
    sample = samples[names.index(match) if match else 0]
    lab_has = []
    if image.taxon and comparison.compare(image.taxon, names) == links.DIFFERENT:
        lab_has = names_of(one for one, name in zip(samples, names) if comparison.find(name).is_species)
    said = (("Place", shown.place(sample)), ("Collected", shown.when(sample)),
            ("Collected by", shown.collector(sample, shown.people())),
            ("Host or other species", shown.filled(sample.associatedTaxa)))
    return {
        "sample": sample, "is_vial": number[0] == links.VIAL, "private": not is_public(sample), "here": image.taxon,
        "name": shown.species(sample), "others": [name for name in names_of(samples) if name != shown.species(sample)],
        "lab_has": lab_has, "said": [row for row in said if row[1]],
    }


@register.inclusion_tag("lab/includes/images_of_sample.html", takes_context=True)
def images_of_samples(context, beetles):
    """On the page of a vial or a record (`beetles` in lab/vial.html): its images, as far as this person may see them."""
    images = list(links.images_of([beetle["sample"] for beetle in beetles], context["request"].user))
    written = dict.fromkeys(image.depicts_specimen.strip() for image in images)
    return {"images": images[:MOST_IMAGES], "more": len(images) - MOST_IMAGES,
            "search": " OR ".join(f'specimen:"{specimen_id}"' for specimen_id in written)}
