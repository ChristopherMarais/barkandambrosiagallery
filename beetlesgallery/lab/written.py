"""
What people wrote about samples before (docs/samples.md, "Questions"): to choose from while somebody types, to write it the same way
again, and to notice what is almost the same.
"""
import re
import unicodedata
from collections import Counter
from difflib import get_close_matches
from functools import lru_cache

from django.db.models import Count
from django.db.models.functions import Lower

from . import shown
from .at_the_lab import OTHER_NAMES, WORDS, letters
from .models import Event, Identification, Project, Sample, Vial

COLUMNS = {field.name: field for model in (Event, Vial, Sample, Identification) for field in model._meta.concrete_fields}
# What people write again and again
AGAIN = {name for name in COLUMNS if OTHER_NAMES.get(name, name) in WORDS} - {"scientificName"} | {"project"}
PEOPLE = ("recordedBy", "associatedCollectors", "identifiedBy")   # the same names are in all of these, more than one with ";" in between
OFTEN = 3   # what was written this many times is right. Something almost the same, that was not, may be a typing mistake
ALIKE = 0.85   # and almost is this much (difflib). In 14 000 collecting events of the lab three of four such words were a mistake


def written_before(name):
    """{what people wrote in this field so far: how many times}, the most used first. Projects in the order of the alphabet."""
    if name == "project":
        return dict(Project.objects.order_by(Lower("name")).values_list("name").annotate(times=Count("vials")))
    return dict(COLUMNS[name].model.objects.exclude(**{name: ""}).values_list(name).annotate(times=Count("pk")).order_by("-times", name))


def to_choose_from(name):
    """The same for who types in this field. What only differs in a dot or in "County", or in the order of a name, is there once."""
    if name == "project":
        return list(written_before(name))
    found = {}
    for text in (*written_before(name), *(people() if name in PEOPLE else ())):
        found.setdefault(_plain(text, in_any_order=name in PEOPLE), text)
    return list(found.values())


def _plain(text, in_any_order=False):
    """The words of it, without what some people leave out: "Clay Co." is "clay"."""
    said = [word for word in re.findall(r"\w+", text.casefold()) if word not in ("county", "co")]
    return " ".join(sorted(said) if in_any_order else said)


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
    often = (written for written, times in before.items() if times >= OFTEN)
    return known or text, [] if before.get(known, 0) >= OFTEN else almost(text, often)


def almost(text, others, alike=ALIKE):
    """The one of the others that is written almost like this, in a list; or an empty one. "Plot 1" and "Plot 2" are not alike."""
    its_numbers = re.findall(r"\d+", text)
    usual = {letters(other): other for other in others if re.findall(r"\d+", other) == its_numbers}
    return [usual[found] for found in get_close_matches(letters(text), usual, 1, alike)]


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
    plain = "".join(letter for letter in unicodedata.normalize("NFKD", name.casefold()) if not unicodedata.combining(letter))
    return tuple(re.findall(r"[^\W\d_]+", plain))


def _as_usual(person, before):
    """What this person is called most of the time, when that is not this, in a list. More than one when it can be several people."""
    mine, words = before.get(person, 0), sorted(_words(person))
    others = [other for other, times in before.items() if times > mine]
    turned = [other for other in others if sorted(_words(other)) == words]   # "Jane Doe"
    if turned or mine >= OFTEN:
        return turned[:1]
    often = [other for other in others if before[other] >= OFTEN]
    return [other for other in often if is_the_same_person(person, other)][:3] or almost(person, often)


def _as_others_called(text):
    before = people()
    known = {_bare(person): person for person in reversed(before)}   # of two the most used one

    def read(between):
        persons = [" ".join(person.split()) for person in re.split(between, text) if person.strip()]
        persons = [known.get(_bare(person), person) for person in persons]
        return persons, [_as_usual(person, before) for person in persons]

    if not re.search(r"\w", text):   # "&"
        return text, []
    persons, usual = read(r"(?i);|&|\band\b")
    if not all(person in before or instead for person, instead in zip(persons, usual)):   # "and" can be a part of a name
        persons, usual = read(";")
    said = "; ".join(persons)
    if len(persons) == 1:
        return said, usual[0]
    return (said if ";" in text else text), ["; ".join(instead[0] if instead else person for person, instead in zip(persons, usual))
                                             ] if any(usual) or ";" not in text else []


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
        is_new = not any({_plain(value) for value in said.values()} <= {_plain(value) for value in one.values()} for one in found)
        if said and is_new:   # else it is the same one, with less said about it
            if point := points.annotate(times=Count("pk")).order_by("-times", "decimalLatitude", "decimalLongitude").first():
                said["coordinates"] = shown.coordinates(point[:2])
            found.append(said)
            if len(found) == most:
                break
    return found
