"""
Where places are, by all that was collected before (docs/samples.md, "Questions"): to fill in the rest of a place that is here already, and
to notice a state, a county or coordinates that cannot be right.
"""
import re

from django.db.models import Count, Q

from beetlesgallery.beetles_app.templatetags.beetle_tags import digit_groups_text

from . import shown
from .darwin_core import degrees_apart, degrees_away
from .models import Event
from .remembering import asked_once
from .written import OFTEN, almost, as_most_write, meaning

AROUND = ("country", "stateProvince", "county")   # what a place is in, the largest first
INSIDE = (*(("locality", around) for around in AROUND), ("stateProvince", "country"), ("county", "stateProvince"))   # what is in what
OF_ONE_SPOT = ("coordinates", "minimumElevationInMeters", "maximumElevationInMeters", "verbatimCoordinates", "verbatimElevation")
NEAR = 3       # degrees, for two places in the same part of a country
OUTSIDE = 25   # degrees from the nearest time zone of a country. In China that is 22 at most
DEGREE = 111.2     # km
SAME_PLACE = 10    # km. People give the coordinates of a trap, or those of the middle of a forest
SAME_STATE = 300   # km from everything else in it
KNOWN = 5          # at least so many places in a state say where it is


def called(locality, most=3):
    """
    Where the places with this name are, the most used one first: [{field: what it says}]. For who would otherwise type all of that
    again. The coordinates are the ones that most of the collecting events there have.
    """
    locality, found = " ".join(locality.split()), []
    there = Event.objects.filter(locality__iexact=locality) if locality else Event.objects.none()
    for where in there.values(*AROUND).annotate(times=Count("pk")).order_by("-times", *AROUND):
        where.pop("times")
        points = there.filter(**where).exclude(decimalLatitude=None).values_list("decimalLatitude", "decimalLongitude")
        said = {name: as_most_write(name, value) for name, value in where.items() if value}
        is_new = not any(said.items() <= one.items() for one in found)
        if said and is_new:   # else it is the same one, with less said about it
            if point := points.annotate(times=Count("pk")).order_by("-times", "decimalLatitude", "decimalLongitude").first():
                said["coordinates"] = shown.coordinates(point[:2])
            found.append(said)
            if len(found) == most:
                break
    return found


def look_at_country(country, place, event):
    """
    What else could be meant by coordinates that do not look right for this country, in a list; None when they do. A sign that was
    forgotten and the two the other way round are the mistakes that people make most; GBIF looks for them too. They show when other
    collecting events in the country (not the `event` with this id) are where the same numbers would be that way, or when this is not even near
    the country.
    """
    def near(one):
        latitude, longitude = one
        return Q(decimalLatitude__range=(latitude - NEAR, latitude + NEAR), decimalLongitude__range=(longitude - NEAR, longitude + NEAR))

    def is_outside(one):
        return (degrees_away(country, one) or 0) > OUTSIDE

    latitude, longitude = place
    ways = [(latitude, -longitude), (-latitude, longitude), (-latitude, -longitude)]
    if abs(longitude) <= 90:
        ways.append((longitude, latitude))
    counts = {f"way{number}": Count("pk", filter=near(one)) for number, one in enumerate((place, *ways))}
    found = Event.objects.exclude(pk=event).filter(country=country).aggregate(**counts)
    here, *there = (found[name] for name in counts)
    if max(there) > here:
        return [ways[there.index(max(there))]]
    if not is_outside(place):
        return None
    nearest = min(ways, key=lambda one: degrees_away(country, one))
    return [] if is_outside(nearest) else [nearest]


@asked_once
def _coordinates_in(country, state, place, event):
    """All that other collecting events have, in this state or (when there is one) at this place in it."""
    there = Event.objects.exclude(pk=event).exclude(decimalLatitude=None).filter(country=country, stateProvince=state)
    return [*(there.filter(locality__iexact=place) if place else there).values_list("decimalLatitude", "decimalLongitude").distinct()]


def look_at_distance(said, event):
    """
    [What is odd about coordinates that are far from where other events say that this place is, or from everything in its state; and then
    what they can be instead]. Empty when nothing is. `said` is what the form says: with one wrong digit it can still be in the country.
    """
    here, country, state, place = said["coordinates"], said.get("country", ""), said.get("stateProvince", ""), said.get("locality")

    def by_distance(points):
        """[(how many kilometres it is from here, a place)], the nearest first."""
        return sorted((degrees_apart(here, one) * DEGREE, one) for one in points)

    if there := place and by_distance(_coordinates_in(country, state, place, event)):
        most, what, instead = SAME_PLACE, "where this place was so far", [shown.coordinates(one) for _, one in there[:3]]
    elif state and len(there := by_distance(_coordinates_in(country, state, "", event))) >= KNOWN:
        most, what, instead = SAME_STATE, f"everything else in {state}", []
    else:
        return []
    nearest = there[0][0]
    return [f"That is {digit_groups_text(round(nearest))} km from {what}.", *instead] if nearest > most else []


@asked_once
def _where_so_far(name, around, place, event):
    """[(a state, the country that it is in, how many other events say so)], the most used one first; or all that this `place` is in."""
    others = Event.objects.exclude(pk=event).exclude(**{around: ""})
    others = others.filter(locality__iexact=place) if place else others
    return [*others.values_list(name, around).annotate(Count("pk")).order_by("-pk__count", around)]


def look_around(name, around, said, event):
    """
    Where this state was so far, when it was written often and never in the country that a form says. The same for a county and its
    state, and for a place. In a list, the most used one first, and an empty one when nothing is odd.
    """
    if not said.get(name) or not said.get(around):
        return []
    place = said[name] if name == "locality" else ""   # there are thousands, and only a few of them have the same letters
    times, where, what = 0, {}, meaning(name, said[name])
    for text, its, count in _where_so_far(name, around, place, event):
        if meaning(name, text) == what:
            times += count
            where.setdefault(meaning(around, its), its)
    is_odd = times >= OFTEN and meaning(around, said[around]) not in where
    return [as_most_write(around, its) for its in where.values()] if is_odd else []


def is_another(place, before):
    """
    Whether this is the name of another place than the one before. "Old Mill, 3 km N", "Old Mil" and another plot of it are not: people give
    the coordinates of the middle.
    """
    words, others = ({*re.findall(r"[^\W\d_]+", text.casefold())} for text in (place, before))
    return not (words <= others or others <= words or almost(place, [before]))
