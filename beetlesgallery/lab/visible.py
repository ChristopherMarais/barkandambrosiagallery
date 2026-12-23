"""
Who sees which samples (docs/samples.md). Whatever lists, counts, finds, links or sends samples starts here, so that a
private sample does not show up anywhere for somebody without "See private samples": not even as a number.
"""
from django.utils import timezone

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_PRIVATE, has_area

from .models import Sample


def visible_samples(user):
    """The samples this person may know about: none, the public ones, or all."""
    if not has_area(user, SAMPLES_BROWSE):
        return Sample.objects.none()
    if has_area(user, SAMPLES_PRIVATE):
        return Sample.objects.all()
    return Sample.objects.filter(public_from__lte=timezone.now().date())


def is_public(sample):
    """The same rule, for one sample that is here already."""
    return sample.public_from is not None and sample.public_from <= timezone.now().date()
