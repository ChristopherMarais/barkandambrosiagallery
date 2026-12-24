"""
What people wrote about samples before (docs/samples.md, "Questions"): to choose from while somebody types, to write it the same way
again, and to notice what is almost the same.
"""
import re
import unicodedata
from collections import Counter, defaultdict
from difflib import get_close_matches
from functools import lru_cache, partial

from django.db.models import Count
from django.db.models.functions import Lower

from . import shown
from .at_the_lab import OTHER_NAMES, WORDS, letters
from .darwin_core import country_code
from .models import Event, Identification, Project, Sample, Vial

COLUMNS = {field.name: field for model in (Event, Vial, Sample, Identification) for field in model._meta.concrete_fields}
# What people write again and again
AGAIN = {name for name in COLUMNS if OTHER_NAMES.get(name, name) in WORDS} - {"scientificName"} | {"project"}
PEOPLE = ("recordedBy", "associatedCollectors", "identifiedBy")   # the same names are in all of these, more than one with ";" in between
OFTEN = 3   # what was written this many times is right. Something almost the same, that was not, may be a typing mistake
ALIKE = 0.85   # and almost is this much (difflib). In 14 000 collecting events of the lab three of four such words were a mistake
KINDS_OF_PLACE = set("province provincia prov state estado district dist region prefecture department departamento county co".split())


def written_before(name):
    """{what people wrote in this field so far: how many times}, the most used first. Projects in the order of the alphabet."""
    if name == "project":
        return dict(Project.objects.order_by(Lower("name")).values_list("name").annotate(times=Count("vials")))
    return dict(COLUMNS[name].model.objects.exclude(**{name: ""}).values_list(name).annotate(times=Count("pk")).order_by("-times", name))


def to_choose_from(name):
    """
    The same for who types in this field: what means the same is there once, the way that most people wrote it. A doubt ("Doe?") is
    not there, and no typing mistake either: what hardly anybody wrote, and is almost the same as something that many people did.
    """
    before, found = written_before(name), {}
    if name == "project":
        return list(before)
    if name in PEOPLE:
        before = before | {one: times for one, times in people().items() if one not in before}
    mistakes = _mistakes(name, before)
    for text in before:
        if "?" not in text and text not in mistakes:
            found.setdefault(meaning(name, text), text)
    return list(found.values())


def _mistakes(name, before):
    """Only compared with what begins with the same letter: that is nearly always typed right, and all the others take too long."""
    def start(text):
        return text[:1].casefold(), *_apart(text)

    often = defaultdict(set)
    for text, times in before.items():
        if times >= OFTEN:
            often[start(text)].add(plain(name, text))
    return {text for text, times in before.items() if times < OFTEN and get_close_matches(plain(name, text), often[start(text)], 1, ALIKE)}


def _apart(text):
    """
    What tells two of a kind apart that are written almost the same: "Plot 1" and "Plot 2", "East Devon" and "West Devon". As
    (the numbers, the points of the compass).
    """
    return tuple(re.findall(r"\d+", text)), tuple(re.findall(r"\b(north|south|east|west)", text.casefold()))


def plain(name, text):
    """
    The letters of what is written in this field, without what some people leave out: spaces, dots and accents, the "County" of a
    county and the "Province" of a state. The words in the name of a person can have any order.
    """
    said = re.findall(r"\w+", _without_accents(text))
    if name in ("stateProvince", "county"):
        said = [word for word in said if word not in KINDS_OF_PLACE] or said
    return letters(" ".join(sorted(said) if name in PEOPLE else said))


def meaning(name, text):
    """The same for two texts that mean the same. A country has more than one name: "PNG" is Papua New Guinea."""
    return name == "country" and country_code(text) or plain(name, text)


def _without_accents(text):
    return "".join(letter for letter in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(letter))


def _bare(text):
    """The letters of it, without the dots that some people leave out: "Ft Lauderdale", "Doe, J". But 1.5 is not 15."""
    return re.sub(r"(?<!\d)\.|\.(?!\d)", "", letters(text))


def as_others_wrote(name, text, now):
    """
    (This text, but with the capitals, spaces and dots that others used for it. What it could be instead, when hardly anybody
    wrote it this way.) Neither when somebody only corrects how it is written now.
    """
    if not text or _bare(text) == _bare(now):
        return text, []
    if name in PEOPLE:
        return _as_others_called(text)
    before, bare = written_before(name), _bare(text)
    known = next((written for written in before if _bare(written) == bare), "")
    often = (written for written, times in before.items() if times >= OFTEN and "?" not in written)
    return known or text, [] if before.get(known, 0) >= OFTEN else almost(text, often, what=partial(plain, name))


def almost(text, others, alike=ALIKE, what=letters):
    """
    The one of the others that is written almost like this, in a list; or an empty one. "Plot 1" and "Plot 2" are two places, but
    "Noth Carolina" is a mistake. `what` says what of a text is compared; when that is the same for two of the others, the first one counts.
    """
    (its_numbers, its_sides), usual = _apart(text), {}
    for other in others:
        numbers, sides = _apart(other)
        if numbers == its_numbers and (sides == its_sides or not (sides and its_sides)):
            usual.setdefault(what(other), other)
    return [usual[found] for found in get_close_matches(what(text), usual, 1, alike)]


# People

def people():
    """{everybody who collected or identified a beetle: how many times}, the most often first."""
    times = Counter()
    for name in PEOPLE:
        for text, count in written_before(name).items():
            times.update({" ".join(person.split()): count for person in text.split(";") if person.strip()})
    return dict(times.most_common())


def is_the_same_person(one, other):
    """
    Whether all words of the one name are in the other, in any order. For a word its first letter is enough: "J. Doe" can be
    "Doe, Jane".
    """
    words, left = _words(one), [*_words(other)]
    for word in sorted(words, key=len, reverse=True):
        found = next((its for its in left if its == word), None) or next(
            (its for its in left if its[0] == word[0] and 1 in (len(its), len(word))), None)
        if found is None:
            return False
        left.remove(found)
    return any(len(word) > 1 for word in {*words} & {*_words(other)})


@lru_cache(maxsize=10_000)   # each person somebody types is compared with everybody who is there
def _words(name):
    """Without capitals, dots and accents."""
    return tuple(re.findall(r"[^\W\d_]+", _without_accents(name)))


def _as_usual(person, before):
    """What this person is called most of the time, when that is not this, in a list. More than one when it can be several people."""
    mine, words = before.get(person, 0), sorted(_words(person))
    others = [other for other, times in before.items() if times > mine and "?" not in other]
    turned = [other for other in others if sorted(_words(other)) == words]   # "Jane Doe"
    if turned or mine >= OFTEN:
        return turned[:1]
    often = [other for other in others if before[other] >= OFTEN]
    return [other for other in often if is_the_same_person(person, other)][:3] or almost(person, often)


def _between_commas(text):
    """
    Each person in "Jane Doe, Rick Roe", in "Doe, Jane, Roe, Rick", and in two lines that became one: "Doe, Jane Roe, Rick". Everything
    else is one person: "Doe, Jane".
    """
    parts = [part.split() for part in text.split(",") if part.strip()]
    if len(parts) > 1 and all(len(part) > 1 for part in parts):
        return [" ".join(part) for part in parts]
    if len(parts) > 2 and all(len(part) > 1 and len(part[-1].strip(".")) > 1 for part in parts[1:-1]):   # not "Doe, J. R., Jr."
        parts = [parts[0], *(piece for part in parts[1:-1] for piece in (part[:-1], part[-1:])), parts[-1]]
    if len(parts) < 4 or len(parts) % 2:
        return [" ".join(text.split())]
    return [f"{' '.join(last)}, {' '.join(first)}" for last, first in zip(parts[::2], parts[1::2])]


def _as_others_called(text):
    before = people()
    known = {_bare(person): person for person in reversed(before)}   # of two the most used one

    def read(between):
        persons = [person for some in re.split(between, text) if some.strip() for person in _between_commas(some)]
        persons = [known.get(_bare(person), person) for person in persons]
        return persons, [_as_usual(person, before) for person in persons]

    if not re.search(r"\w", text):   # "&"
        return text, []
    persons, usual = read(r"(?i)[;/&]|\band\b")
    if not all(person in before or instead or "," in person for person, instead in zip(persons, usual)):   # "and" can be a part of a name
        persons, usual = read("[;/]")
    said = "; ".join(persons)
    if len(persons) == 1:
        return said, usual[0]
    is_clear = len(persons) == len([some for some in text.split(";") if some.strip()])   # nothing else is between them
    return (said if is_clear else text), ["; ".join(instead[0] if instead else person for person, instead in zip(persons, usual))
                                          ] if any(usual) or not is_clear else []


# Places

def places_called(locality, most=3):
    """
    Where the places with this name are, the most used one first: [{field: what it says}]. For who would otherwise type all of that
    again. The coordinates are the ones that most of the collecting events there have.
    """
    locality, found, around = " ".join(locality.split()), [], ("country", "stateProvince", "county")
    there = Event.objects.filter(locality__iexact=locality) if locality else Event.objects.none()
    for where in there.values(*around).annotate(times=Count("pk")).order_by("-times", *around):
        where.pop("times")
        points = there.filter(**where).exclude(decimalLatitude=None).values_list("decimalLatitude", "decimalLongitude")
        said = {name: value for name, value in where.items() if value}
        means = {meaning(name, value) for name, value in said.items()}
        is_new = not any(means <= {meaning(name, value) for name, value in one.items()} for one in found)
        if said and is_new:   # else it is the same one, with less said about it
            if point := points.annotate(times=Count("pk")).order_by("-times", "decimalLatitude", "decimalLongitude").first():
                said["coordinates"] = shown.coordinates(point[:2])
            found.append(said)
            if len(found) == most:
                break
    return found
