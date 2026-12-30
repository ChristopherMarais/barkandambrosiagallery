"""
Who sees which samples (docs/samples.md). Whatever lists, counts, finds, links or sends samples starts here, so that a
private sample does not show up anywhere for somebody without "See private samples": not even as a number. Nor does one that
was removed, unless the page asks for those too. (Who decides about names sees them, and how many samples have each: name_views.py.)
"""
from django.db.models import FilteredRelation, Q
from django.utils import timezone

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_PRIVATE, has_area

from .models import Sample


def visible_samples(user, removed=False):
    """
    The samples this person may know about: none, the public ones, or all. With `removed` also the ones that somebody took out,
    for who sees private samples. To find them by what they are said to be now, filter on current__taxon__genus, for example;
    to bring that along, select_related("current__taxon").
    """
    samples = Sample.objects.annotate(   # to read them with all that belongs to them: read(with_everything(samples))
        current=FilteredRelation("identifications", condition=Q(identifications__is_current=True)))
    if not has_area(user, SAMPLES_BROWSE):
        return samples.none()
    if not has_area(user, SAMPLES_PRIVATE):
        return public_samples(samples)
    return samples if removed else samples.filter(gone_since=None)


def public_samples(samples):
    """Of these, the ones that somebody without "See private samples" sees: for what is made to be passed on."""
    return samples.filter(vial__public_from__lte=timezone.now().date(), gone_since=None)


def with_everything(samples):
    """With the vial, where it is from, and what each is said to be, all in one query."""
    return samples.select_related("vial__event", "vial__project", "current__taxon")


def read(samples):
    """
    The samples of with_everything, one by one. Django leaves `current` unset where there is no identification, and then each
    such sample would ask the database again: this says that there is none.
    """
    for sample in samples:
        sample.__dict__.setdefault("current", None)
        yield sample
