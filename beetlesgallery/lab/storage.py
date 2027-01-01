"""
Where vials and pins are kept (docs/samples.md, "Storage"): the list of places that people make, and where on it each vial is.

A vial can say itself where it is ("Kept at"): with the way to a place on the list, "Freezer 2 > Box 13", or with something that is not on it. When
it says nothing, its number does: a box can have the vials 1201 to 1300. And when it only says in which room or building it is, it is in the box
there that has its number.

In a form people can leave out what a place is in ("Box 13"). What is saved always has the whole way, so that it still means the same when there is
another Box 13 one day. When a place gets another name, or goes somewhere else, all vials that say that they are there say the new way.
"""
import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from itertools import chain
from operator import itemgetter

from django.db.models import Count, Q
from django.urls import reverse
from django.utils.functional import cached_property

from . import editing, shown
from .at_the_lab import letters, one_line
from .models import StorageNumbers, StoragePlace, Update, Vial
from .remembering import asked_once
from .written import LONGEST_LINE, almost, written_before

STEP = ">"   # between a place and what is in it
ANY_STEP = re.compile(r">+|[→›»]")
OTHER_STEPS = re.compile(r"[,;/\\|]")   # "Freezer 2, Box 13". But that can also be one name: "Museum of Nowhere, Norway"
LONGEST = StoragePlace._meta.get_field("name").max_length
NOT_YET = "No place yet"   # what to ask for instead of a place, to find the samples without one
OFFERS = 3   # at most, when somebody types a place that is not on the list
AT_ONCE = 500
A_FEW = 500   # numbers in a row: a filter for samples has them one by one


class Gone(Exception):
    """Somebody took this place off the list."""


def page_of(place):
    """The page of a place, or of the whole list for None."""
    return reverse("samples_storage_place", args=[place.pk]) if place else reverse("samples_storage")


def steps_in(text):
    """The names in "Freezer 2 > Box 13", or in "Freezer 2 -> Box 13", from the outside to the inside."""
    *around, last = ANY_STEP.split(text)
    return [name for name in map(one_line, (*(name.rstrip("-=") for name in around), last)) if name]


def way(names):
    """The opposite."""
    return f" {STEP} ".join(names)


def too_long(text, more=0):
    """What is wrong with the length of the way to a place, in words, or "". With the longest one in it (`more` letters) it has to fit in what a vial says."""
    if any(len(name) > LONGEST for name in steps_in(text)):
        return "That is too long for a name."
    return f"That is too long: with all that it is in, it can have {LONGEST_LINE} letters." if len(text) + more > LONGEST_LINE else ""


def _in_order(name):
    """To sort names by: "Box 2" comes before "Box 10"."""
    return [int(part) if at % 2 else part for at, part in enumerate(re.split(r"(\d+)", name.casefold()))]


class Places:
    """
    The whole list, as it is now. `all` is {the id of a place: the StoragePlace}, each with its `names` (the steps to it, from the outside) and its
    `way`, the ids `within` it is, with its own, and its `ranges` of numbers. Each place comes right before all that is in it.
    """

    def __init__(self):
        found, ranges = StoragePlace.objects.in_bulk(), defaultdict(list)
        self._numbers = [*StorageNumbers.objects.order_by("first").values_list("first", "last", "place")]
        self._firsts = [first for first, _, _ in self._numbers]
        for first, last, pk in self._numbers:
            ranges[pk].append([first, last])
        for place in found.values():
            steps = [place]
            while steps[0].inside_id:
                steps.insert(0, found[steps[0].inside_id])
            place.names, place.within, place.ranges = [step.name for step in steps], [step.pk for step in steps], joined(ranges[place.pk])
            place.way, place.letters = way(place.names), _letters(place.names)
        self.all = {place.pk: place for place in sorted(found.values(), key=lambda place: [*map(_in_order, place.names)])}
        self._by_letters, self._called = {place.letters: place for place in self.all.values()}, {"": None}

    def one(self, pk):
        if pk not in self.all:
            raise Gone
        return self.all[pk]

    @cached_property
    def said(self):
        """What vials say about where they are: {a text: the place, or None when that is not on the list}, the most used first."""
        return {text: self.called(text) for text in written_before("storageLocation")}

    @cached_property
    def others(self):
        """The ones that are not on the list."""
        return [text for text, place in self.said.items() if not place]

    def called(self, text):
        """The place that somebody means who wrote all of the way to it, or None when it is not on the list."""
        if text not in self._called:   # many vials say the same
            self._called[text] = self._by_letters.get(_letters(steps_in(text)))
        return self._called[text]

    def with_number(self, number):
        """The place that has the vial with this number, or None."""
        at = bisect_right(self._firsts, number) - 1 if isinstance(number, int) else -1
        return self.all[self._numbers[at][2]] if at >= 0 and number <= self._numbers[at][1] else None

    def where(self, number, text):
        """Where a vial with this number is, that says this itself. None when nobody knows, or when that is not on the list."""
        own, by_number = self.called(text), self.with_number(number)
        if text and (own is None or by_number is None or own.pk not in by_number.within):
            return own
        return by_number

    def outside(self, place):
        """What it is in, or None."""
        return self.all.get(place.inside_id)

    def inside(self, place):
        """The place itself, and then all that is in it."""
        return [one for one in self.all.values() if place.pk in one.within]

    def is_at(self, text, place):
        """Whether this is the way to the place itself, or to something in it that need not be there yet."""
        return _letters(steps_in(text))[:len(place.letters)] == place.letters

    def next_after(self, place):
        """
        What the next one is most likely, for who goes along the boxes of a freezer: {"name": "Box 14", "inside": "Freezer 2", "numbers": [[1301, 1400]]}.
        The boxes of all freezers can be numbered in one row. Only when another freezer has a box with this same name, each of them starts at 1.
        """
        around, found, name = place.names[:-1], re.fullmatch(r"(.*?)(\d{1,9})(\D*)", place.name), ""
        in_one_row = sum(one.letters[-1] == place.letters[-1] for one in self.all.values()) == 1
        taken = {one.letters[-1] for one in self.all.values() if in_one_row or one.inside_id == place.inside_id}
        for number in range(int(found[2]) + 1, int(found[2]) + len(self.all) + 2) if found else ():
            name = f"{found[1]}{number:0{len(found[2])}}{found[3]}"
            if letters(name) not in taken:
                break
        return {"name": name, "inside": way(around), "numbers": self._next_numbers(place.ranges)}

    def _next_numbers(self, ranges):
        """So many numbers in a row as these are, the first ones after them that no place has. None after a single vial, or after more than one row."""
        if len(ranges) != 1 or ranges[0][0] == ranges[0][1]:
            return []
        [[first, last]] = ranges
        start, more = last + 1, last - first
        for other, its_last, _ in self._numbers[bisect_right(self._firsts, last):]:
            if other > start + more:
                break
            start = its_last + 1
        return [[start, start + more]]

    def steps_to(self, place):
        """[(the name of each place on the way to this one, with its own; its page)]"""
        return [(self.all[pk].name, page_of(self.all[pk])) for pk in place.within]

    def with_some_of(self, ranges, but=None):
        """The places that have some of these numbers, without the one with the id `but`: [(the place, which ones it has)]."""
        its = defaultdict(list)
        for first, last, (_, _, pk) in _overlaps(ranges, self._numbers):
            its[pk].append([first, last])
        return [(place, joined(its[pk])) for pk, place in self.all.items() if pk in its and pk != but]

    def _ending_with(self, names):
        """The place that these names are the whole way to. Or else all places of which the way ends with them."""
        its = _letters(names)
        if its in self._by_letters:
            return [self._by_letters[its]]
        return [place for place in self.all.values() if place.letters[-len(its):] == its]

    def meant(self, text):
        """
        [the way to each place that somebody can mean who types this]. What a place on the list is in can be left out: "Box 13". One that is not
        there yet is in what they wrote before it: "Freezer 2 > Box 14". Something that others wrote stays the way they did.
        """
        names = steps_in(text)
        for known in range(len(names), 0, -1):
            if found := self._ending_with(names[:known]):
                return [way([*place.names, *names[known:]]) for place in found]
        its = _letters(names)
        return [next((one for one in self.others if _letters(steps_in(one)) == its), way(names))] if names else []

    def nearly(self, text):
        """What somebody can have meant by the way to a place that is not on the list: [the way to another one]."""
        names = steps_in(text)
        known = next((place for some in range(len(names) - 1, 0, -1) if (place := self.called(way(names[:some])))), None)
        new, found = names[len(known.names) if known else 0:], []
        if known:   # "Room 1 > Box 13", and that one is in a freezer there
            found += [place.way for place in self.inside(known) if place.letters[-len(new):] == _letters(new)]
        beside = {place.name: place for place in self.all.values() if known is None or place.inside_id == known.pk}
        found += [way([*beside[name].names, *new[1:]]) for name in nearly_called(new[0], beside)]
        parts = [*map(one_line, OTHER_STEPS.split(text))]
        if len(parts) > 1 and all(parts):   # "Freezer 2, Box 13", or "Box 13, Freezer 2"
            both = [one for order in (parts, parts[::-1]) if self._ending_with(order[:1]) for one in self.meant(way(order))]
            found += [one for one in both if self.called(one)] or both
        found += nearly_called(text, self.others)
        return [one for one in dict.fromkeys(found) if one != text][:OFFERS]

    def find(self, text):
        """
        The places that somebody looks for, the best first: the one with the vial that has this number, the ones that are called this, and then all that
        have these words in the way to them.
        """
        text = one_line(text).casefold()
        words, number, names = text.split(), A_VIAL.fullmatch(text), steps_in(text)
        found = [self.with_number(int(number[1]))] if number else []
        found += self._ending_with(names) if names else []
        found += [place for place in self.all.values() if words and all(word in place.way.casefold() for word in words)]
        return [*{place.pk: place for place in found if place}.values()]


@asked_once
def places():
    return Places()


def nearly_called(name, others):
    """The one of these names that is almost the same, in a list, or an empty one. But "Cabinet A" and "Cabinet B" are two, like "Box 1" and "Box 2"."""
    def short(text):
        return [word for word in re.findall(r"\w+", text.casefold()) if len(word) < 3]

    return almost(name, [one for one in others if short(one) == short(name)])


def _letters(names):
    """The same for two ways to write the same: capitals and spaces mean nothing."""
    return tuple(map(letters, names))


# The numbers of a place

class Unreadable(Exception):
    """What is wrong with the numbers that somebody typed, in words."""


A_VIAL = re.compile(r"(?:vial |#)?(\d{1,9})")
A_RANGE = re.compile(r"(?:vials? |#)?(\d{1,9})(?: ?(?:to|until|through|-) ?(\d{1,9}))?")
BETWEEN = re.compile(r"[,;&\n]|\band\b")
TWO_OR_ONE = re.compile(r"(?<!\d)\d{1,3}(?:,\d{3})+(?!\d)")   # "1,201" can be one number, and two


def read_numbers(text):
    """[[the first, the last]], the lowest first, for "1201 to 1300, 1350". Unreadable when it is something else."""
    text, found = text.translate(shown.MARKS).casefold(), []
    if unclear := TWO_OR_ONE.search(text):
        one = unclear[0]
        raise Unreadable(f"Is “{one}” one number? Then write {one.replace(',', '')}. Else put a space after the comma: {one.replace(',', ', ')}.")
    for part in filter(None, map(one_line, BETWEEN.split(text))):
        said = A_RANGE.fullmatch(part)
        if not said:
            raise Unreadable(f"Write “{part}” like 1201 to 1300, or 1350.")
        first, last = int(said[1]), int(said[2] or said[1])
        if first < 1:
            raise Unreadable("The lowest number of a vial is 1.")
        if last < first:
            raise Unreadable(f"In “{part}” the last number is lower than the first.")
        found.append([first, last])
    return joined(found)


def joined(ranges):
    """The same numbers in as few ranges as there can be: 1 to 50 and 51 to 100 are 1 to 100."""
    found = []
    for first, last in sorted(ranges):
        if found and first <= found[-1][1] + 1:
            found[-1][1] = max(found[-1][1], last)
        else:
            found.append([first, last])
    return found


def _overlaps(ranges, others):
    """
    (the first, the last, which one of the others) for all that is in both. The `others` have the lowest first, and no number twice: boxes with
    vials from all over, the ones of a species each, can have many thousands of them.
    """
    for first, last in ranges:
        at = bisect_left(others, first, key=itemgetter(1))   # the first one that does not end before this
        while at < len(others) and others[at][0] <= last:
            yield max(first, others[at][0]), min(last, others[at][1]), others[at]
            at += 1


def in_both(ranges, others):
    """The numbers that are in both. For the others, see _overlaps()."""
    return joined([first, last] for first, last, _ in _overlaps(ranges, others))


def without(ranges, others):
    """These numbers, but not the others. For those, see _overlaps()."""
    left = []
    for first, last in ranges:
        for its_first, its_last in in_both([[first, last]], others):
            left += [[first, its_first - 1]] if first < its_first else []
            first = its_last + 1
        left += [[first, last]] if first <= last else []
    return left


def in_words(ranges):
    """"1201 to 1300 and 1350", all of them: read_numbers() reads that too."""
    return shown.ranges_in_words(ranges, most=len(ranges) * 2)


def how_many(ranges):
    return sum(last - first + 1 for first, last in ranges)


# Updating the list

WAY, NUMBERS, NOTES = shown.OF_A_PLACE   # what an update of a place says


def _about(place):
    """What an update says about a place."""
    return {WAY: place.way, NUMBERS: in_words(place.ranges), NOTES: place.notes}


def _write_down(different, kind, by, why=""):
    """What happened, for good: {the id of a place: (what _about said before, what it says now)}."""
    nothing = dict.fromkeys(shown.OF_A_PLACE, "")
    updates = {pk: {name: [was[name], now[name]] for name in nothing if was[name] != now[name]}
               for pk, (was, now) in ((pk, (nothing | was, nothing | now)) for pk, (was, now) in different.items())}
    Update.objects.bulk_create((Update(table=Update.STORAGE, number=pk, kind=kind, by=by, why=why, values=values)
                                for pk, values in updates.items() if values), batch_size=AT_ONCE)


def add(wanted, by, why="", notes=""):
    """
    Put these places on the list, {the way to one: its ranges of numbers}, with all that they are in, as far as they are not there yet. One that is
    there, and has no numbers yet, can get them too. Returns the ids of the new ones.
    """
    with editing.saving():
        there, new, different, given = {place.letters: place.pk for place in Places().all.values()}, {}, {}, {}
        for text, ranges in wanted.items():
            names, inside = steps_in(text), None
            for some in range(1, len(names) + 1):
                its, about = _letters(names[:some]), {WAY: way(names[:some])}
                if some == len(names) and ranges:
                    about[NUMBERS] = in_words(ranges)
                if its not in there:
                    about |= {NOTES: notes} if some == len(names) else {}
                    there[its] = StoragePlace.objects.create(name=names[some - 1], inside_id=inside, notes=about.get(NOTES, "")).pk
                    new[there[its]] = {}, about
                elif NUMBERS in about:
                    different[there[its]] = {WAY: about[WAY]}, about
                inside = there[its]
            if ranges:
                given[inside] = ranges
        if given:
            _give_numbers(given, by)
        _write_down(new, Update.Kind.ADDED, by, why)
        _write_down(different, Update.Kind.UPDATED, by, why)
        return [*new]


def keep(ways, by, why=""):
    """The same for places that a vial says it is at: none of them has numbers then."""
    return add(dict.fromkeys(filter(None, ways), ()), by, why)


def save(pk, by, *, name, inside, ranges, notes):
    """
    What a place is called, the id of the one that it is in (or None), its numbers and the notes. Every vial that says that it is there, or in
    something in it, says the new way from now on. Returns how many that were.
    """
    with editing.saving():
        before = Places()
        place = before.one(pk)
        if inside and pk in before.one(inside).within:   # the form says so in words. Nobody could open the list after that
            raise ValueError("A place cannot be in itself")
        StoragePlace.objects.filter(pk=pk).update(name=name, inside=inside, notes=notes)
        if ranges != place.ranges:
            _give_numbers({pk: ranges}, by)
        after = Places()
        _write_down({pk: (_about(place), _about(after.all[pk]))}, Update.Kind.UPDATED, by)
        if place.way == after.all[pk].way:
            return 0
        return _say({one.pk: after.all[one.pk].way for one in before.inside(place)}, before, by, "The place was renamed or moved")


def _give_numbers(given, by):
    """These numbers, {the id of a place: its ranges}, are there from now on and nowhere else: the database refuses a number that is in two places."""
    now, different, all_of_them = dict(given), {}, joined(chain.from_iterable(given.values()))
    for place, _ in Places().with_some_of(all_of_them):
        if place.pk not in given:
            now[place.pk] = without(place.ranges, all_of_them)
            different[place.pk] = _about(place), _about(place) | {NUMBERS: in_words(now[place.pk])}
    StorageNumbers.objects.filter(place__in=now).delete()
    StorageNumbers.objects.bulk_create(StorageNumbers(place_id=pk, first=first, last=last) for pk, ranges in now.items() for first, last in ranges)
    _write_down(different, Update.Kind.UPDATED, by, "These vials belong in another place now")


def _say(new_ways, before, by, why):
    """The vials that say that they are at one of these places, {its id: the new way to it}, say that from now on. Returns how many."""
    changes = {}
    for vial, text in Vial.objects.exclude(storageLocation="").values_list("pk", "storageLocation"):
        place = before.called(text)
        if place and place.pk in new_ways:
            changes[vial] = {"storageLocation": (text, new_ways[place.pk])}
    return len(editing.save_vials(changes, by, why=why))


def join(pk, into, by):
    """
    A place that is another one, by another name: its vials say that one, and its numbers and notes go along. Only for one with nothing in it.
    Returns how many vials that were.
    """
    with editing.saving():
        before = Places()
        place, other = before.one(pk), before.one(into)
        count = _say({pk: other.way}, before, by, "The two places are one now")
        StorageNumbers.objects.filter(place=pk).update(place=into)
        StoragePlace.objects.filter(pk=into).update(notes="\n".join(filter(None, dict.fromkeys((other.notes, place.notes)))))
        _take_off([place], by, f"It is the same as {other.way}")
        _write_down({into: (_about(other), _about(Places().all[into]))}, Update.Kind.UPDATED, by, f"{place.way} is the same")
        return count


def remove(pk, by):
    """Take a place off the list, with all that is in it. What vials say themselves stays. Returns how many places that were."""
    with editing.saving():
        there = Places()
        gone = there.inside(there.one(pk))
        _take_off(gone, by)
        return len(gone)


def take_back(pks, by, why):
    """Of these places, that came on the list with a table that is undone now, those go again that nothing is at, and that nobody has updated since."""
    if not pks:
        return
    there = Places()
    touched = {*Update.objects.filter(table=Update.STORAGE, number__in=pks).exclude(kind=Update.Kind.ADDED).values_list("number", flat=True)}
    used = {place.pk for place in there.said.values() if place}
    stay = {pk for place in there.all.values() if place.pk not in pks or place.ranges or place.pk in touched | used for pk in place.within}
    _take_off([place for place in there.all.values() if place.pk not in stay], by, why)


def _take_off(gone, by, why=""):
    _write_down({place.pk: (_about(place), {}) for place in gone}, Update.Kind.GONE, by, why)
    for deep in sorted({len(place.within) for place in gone}, reverse=True):   # what is in a place goes before it
        StoragePlace.objects.filter(pk__in=[place.pk for place in gone if len(place.within) == deep]).delete()


# What is where

def count(samples):
    """
    How many of these samples are in each place, with all that is in it: ({its id: how many}, {a text that is not on the list: how many, the most
    first}, how many have no place yet).
    """
    there, here, others, nowhere = places(), Counter(), Counter(), 0
    for number, text, times in samples.order_by().values_list("vial__number", "vial__storageLocation").annotate(times=Count("pk")):
        if place := there.where(number, text):
            here[place.pk] += times
        elif text:
            others[text] += times
        else:
            nowhere += times
    with_all = Counter()
    for pk, times in here.items():
        with_all.update(dict.fromkeys(there.all[pk].within, times))
    return with_all, dict(sorted(others.items(), key=lambda one: (-one[1], one[0].casefold()))), nowhere


def by_number(ranges, number="vial__number"):
    """Which samples are in a vial with one of these numbers, to filter samples with. For a filter of vials the `number` is only "number"."""
    found, one_by_one = Q(), []
    for first, last in joined(ranges):
        if last - first < A_FEW:   # the database is quicker with one long list of numbers than with very many ranges
            one_by_one += range(first, last + 1)
        else:
            found |= Q((f"{number}__range", (first, last)))
    return found | Q((f"{number}__in", one_by_one))


def samples_in(there, place):
    """Which samples are at this place, or in something in it, to filter samples with."""
    own = [text for text, at in there.said.items() if at and place.pk in at.within]
    return Q(vial__storageLocation__in=own) | _by_their_number(there, place, there.inside(place))


def samples_right_at(there, place):
    """The same, but not what is in something in it."""
    own, deeper = [text for text, at in there.said.items() if at is place], by_number(every_range(there.inside(place)[1:]))
    return Q(vial__storageLocation__in=own) & (Q(vial__number=None) | ~deeper) | _by_their_number(there, place, [place])


def _by_their_number(there, place, some):
    """Which ones are in some places by number: their vials say nothing else, or only in which room or building that is."""
    around = [text for text, at in there.said.items() if at and at.pk in place.within[:-1]]
    return Q(vial__storageLocation__in=["", *around]) & by_number(every_range(some))


def samples_at(text):
    """
    Which samples are at the place that somebody asks for, or in something in it, to filter samples with. Of a place on the list its name is enough.
    Anything else can also be a part of what is written.
    """
    there = places()
    wanted = [place for place in map(there.called, there.meant(text)) if place]
    others = [one for one in there.others if letters(one) == letters(text)]
    if not wanted and not others:
        if letters(text) == letters(NOT_YET):
            return Q(vial__storageLocation="") & (Q(vial__number=None) | ~by_number(every_range(there.all.values())))
        part = one_line(text).casefold()
        wanted = [place for place in there.all.values() if part in place.way.casefold()]
        others = [one for one in there.others if part in one.casefold()]
    found = Q(vial__storageLocation__in=others)
    for place in wanted:
        found |= samples_in(there, place)
    return found


def every_range(some):
    return [one for place in some for one in place.ranges]


def to_choose_from():
    """All places on the list, and then what people wrote that is not on it, the most used first."""
    there = places()
    return [*(place.way for place in there.all.values()), *there.others]
