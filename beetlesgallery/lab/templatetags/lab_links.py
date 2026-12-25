"""What the pages of the gallery say about the lab's samples, and those of the samples about its images (lab/links.py)."""
from urllib.parse import urlencode

from django import template
from django.utils.html import format_html

from beetlesgallery.beetles_app.areas import ANNOTATE, SAMPLES_BROWSE, SAMPLES_EDIT, TAXONOMY_BROWSE, UPLOAD, has_area

from .. import browse, links, shown
from ..visible import visible_samples
from .lab_names import species

register = template.Library()
register.filter("not_public", shown.not_public)

MOST_IMAGES = 24     # as many as "Other images of this specimen" shows
MOST_COUNTRIES = 8   # of the samples of a taxon, before "Show all"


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


@register.simple_tag(takes_context=True)
def samples_of_images(context, images):
    """
    On a page with many images: {specimen ID: its samples}, for to_sample and lab_says. `images` are the beetles on them, or images with
    their beetles in active_rois. One query for all, and none for who may not browse samples.
    """
    beetles = [beetle for image in images or () for beetle in getattr(image, "active_rois", [image])]
    return links.by_specimen([beetle.depicts_specimen for beetle in beetles], context["request"].user)


@register.filter
def to_sample(specimen_id, at_lab):
    """A specimen ID, as a link when it is that of a sample in `at_lab` (samples_of_images)."""
    if specimen_id not in at_lab:
        return specimen_id
    return format_html('<a href="{}" class="underline hover:text-gray-600 hit-area" title="The sample at the lab">{}</a>',
                       links.page(links.read(specimen_id)), specimen_id)


@register.simple_tag
def lab_says(image, at_lab):
    """
    Of an image with its beetles in active_rois: [the sample in short, with `is_different` when the lab has another species], for each
    specimen ID on it that has one.
    """
    found = {}
    for beetle in image.active_rois:
        if samples := at_lab.get(beetle.depicts_specimen):
            number = links.read(beetle.depicts_specimen)
            is_different = links.compare(beetle.taxon, [one.current and one.current.taxon for one in samples]) == links.DIFFERENT
            found.setdefault(number, links.in_short(number, samples) | {"is_different": False})["is_different"] |= is_different
    return list(found.values())


@register.inclusion_tag("lab/includes/images_of_sample.html", takes_context=True)
def images_of_samples(context, beetles):
    """
    On the page of a vial or a record (`beetles` in lab/vial.html): its images, as far as this person may see them. Also when
    the vial is empty: the images that still have its number are to be corrected. One of a species that is not among these beetles
    says so (`is_another`). Who may upload images or edit samples reads how one gets here.
    """
    request, samples, number = context["request"], [beetle["sample"] for beetle in beetles], context["vial"].number
    found = links.images_of(samples, request.user) if samples else links.images_of_vial(number, request.user)
    images = list(found.select_related("image_asset", "taxon").order_by("image_asset", "id").distinct("image_asset"))   # one with two beetles once
    shown_here = len(images) if request.GET.get("images") == "all" else MOST_IMAGES
    for image in images:
        of = links.read(image.depicts_specimen)
        at_lab = [one.current and one.current.taxon for one in samples if not one.gone_since and of in links.numbers_of(one)]
        image.is_another = bool(at_lab) and links.compare(image.taxon, at_lab) == links.DIFFERENT
    upload = has_area(request.user, UPLOAD)
    return {"images": images[:shown_here], "more": len(images) - shown_here, "upload": upload, "annotate": has_area(request.user, ANNOTATE),
            "specimen_id": (upload or has_area(request.user, SAMPLES_EDIT)) and context["count"] and links.for_a_photo(
                (links.VIAL, number) if number else (links.RECORD, samples[0].pk))}


@register.inclusion_tag("lab/includes/samples_of_taxon.html", takes_context=True)
def samples_of_taxon(context):
    """
    In the Taxonomy Browser, on the page of a species (`taxon`) or of a group (`rank` and `title`): how many samples of it there are and
    from which countries, each with a link to the list. Found as the list finds them, so that the numbers are the same there. Not
    where facts are edited.
    """
    user, taxon, rank = context["request"].user, context.get("taxon"), context.get("rank")
    if context.get("editing") or not has_area(user, SAMPLES_BROWSE):
        return {}
    asked = {"species": taxon.scientific_name} if taxon else {rank: context.get("title")}
    if not taxon and rank not in browse.EXACT:   # a subtribe
        return {}
    visible = visible_samples(user)
    countries = browse.by_country(browse.narrow(visible, asked, visible, False, user)[0])
    years = sorted({day.year for row in countries for day in (row["first_day"], row["last_day"]) if day})
    return {
        "samples": sum(row["samples"] for row in countries), "asked": urlencode(asked), "most": MOST_COUNTRIES,
        "years": " to ".join(dict.fromkeys(map(str, (years[0], years[-1])))) if years else "",
        "countries": [(row["country"], row["samples"], urlencode(asked | {"country": row["country"]})) for row in countries],
    }
