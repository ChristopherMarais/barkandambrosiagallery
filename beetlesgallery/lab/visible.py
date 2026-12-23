"""
Who sees which samples (docs/samples.md). Whatever lists, counts, finds, links or sends samples starts here, so that a
private sample does not show up anywhere for somebody without "See private samples": not even as a number.
"""
from django.db.models import FilteredRelation, Q
from django.utils import timezone

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_PRIVATE, has_area

from .models import Sample


def visible_samples(user):
    """
    The samples this person may know about: none, the public ones, or all. To find them by what they are said to be now,
    filter on current__taxon__genus, for example; to bring that along, select_related("current__taxon").
    """
    samples = Sample.objects.annotate(
        current=FilteredRelation("identifications", condition=Q(identifications__is_current=True)))
    if not has_area(user, SAMPLES_BROWSE):
        return samples.none()
    if has_area(user, SAMPLES_PRIVATE):
        return samples
    return public_samples(samples)


def public_samples(samples):
    """Of these, the ones that somebody without "See private samples" sees: for what is made to be passed on."""
    return samples.filter(vial__public_from__lte=timezone.now().date())
