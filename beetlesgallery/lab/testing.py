"""Made-up samples for the tests of this app. (Not named test_*.py: it holds no tests.)"""
import itertools

from django.contrib.auth import get_user_model

from beetlesgallery.beetles_app.models import AreaGrant

from .models import Sample, Taxon

_seq = itertools.count(1)


def make_name(name="Madeupus exemplum", **fields):
    """A name in the lab's species list."""
    n = next(_seq)
    fields.setdefault("taxonID", 900000 + n)
    return Taxon.objects.create(scientificName=name, **fields)


def make_sample(**fields):
    """A sample; public, unless uffeIsPublic=0 is given."""
    n = next(_seq)
    fields.setdefault("uffeID", 900000 + n)
    return Sample.objects.create(**fields)


def person(name, *switches):
    """An account with these switches given to it."""
    user = get_user_model().objects.create_user(name, password="pw")
    AreaGrant.objects.bulk_create([AreaGrant(user=user, area=key) for key in switches])
    return user
