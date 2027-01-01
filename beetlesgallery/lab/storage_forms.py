"""
The forms for the places where samples are kept (storage_views.py; docs/samples.md, "Storage"). They ask back about what looks like a mistake, the way
the forms for samples do (forms.py). storage.py saves what they say.
"""
import re
from bisect import insort
from itertools import chain
from string import digits
from urllib.parse import urlencode

from django import forms
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.html import format_html, format_html_join

from beetlesgallery.beetles_app.templatetags.beetle_tags import digit_groups_text

from . import shown, storage
from .forms import INPUT, ONE_LINE, AskingForm, InPlace, Text, ask_about_a_new_place, notes
from .storage import Places, Unreadable, how_many, in_both, in_words, page_of, read_numbers, steps_in, way
from .written import written_before

MANY = 1000       # vials in one place. A box has some 100
AT_MOST = 1000    # places that somebody adds at once
FIRST_FEW = 10    # mistakes in many lines, that are told at once
BY_NUMBER = ("Vials", "A vial that says nothing else is in the place with its number. What it says itself stands under “Kept at” in its own form.")


class OwnName(Text):
    """What a place is called, without what it is in."""

    def to_python(self, value):
        name = super().to_python(value)
        if storage.ANY_STEP.search(name):
            raise ValidationError("Write only its own name here. What it is in goes in the next box.")
        if len(name) > storage.LONGEST:
            raise ValidationError("That is too long for a name.")
        return name


class Numbers(Text):
    """Vials by their numbers: "1201 to 1300, 1350"."""

    def to_python(self, value):
        try:
            return read_numbers(super().to_python(value))
        except Unreadable as problem:
            raise ValidationError(str(problem)) from problem

    def prepare_value(self, value):
        return value if isinstance(value, str) else in_words(value or [])


class Lines(Text):
    """With the empty lines at the start: what we say about line 3 has to be about the third one in the box."""

    def to_python(self, value):
        text = super().to_python(value)
        return text and "\n" * value[:len(value) - len(value.lstrip())].count("\n") + text


def box(example, **more):
    return forms.TextInput({"class": ONE_LINE, "autocomplete": "off", "placeholder": example} | more)


def link_to(place):
    return format_html('<a href="{}" target="_blank" rel="noopener" class="underline hit-area">{}</a>', page_of(place), place.way)


def are(count, one="is", more="are"):
    return one if count == 1 else more


class AboutPlaces(AskingForm):
    """What these forms have in common. `tips` are for the info button of the page, and `place` is the one that somebody came from."""
    place = None
    tips = ()

    @cached_property
    def there(self):
        return storage.places()

    def field_for(self, name):
        if name == "inside":
            field = InPlace(label="In", required=False, is_words=True, widget=box("For example: Freezer 2", list="written-inside"))
            field.there = self.there
            return field
        return Text(label="Notes", required=False, widget=notes())

    def look(self, said, changed):
        if "inside" in changed:
            ask_about_a_new_place(self, "inside")

    def next_page(self):
        """Where somebody goes after this."""
        return page_of(self.place)


class PlaceForm(AboutPlaces):
    """A place that is on the list."""
    sections = (("Place", "name inside numbers notes"),)
    tips = (("In", "What the place is in: a box in a freezer, and the freezer in a room. Leave it empty for what stands by itself, like a museum."),
            ("From Excel", "Copy a column with the numbers of the vials, and paste it under “Vials”."), BY_NUMBER)
    same = None   # the place that it is, by another name

    def __init__(self, pk, data=None):
        self.place = self.there.one(pk)
        super().__init__(data)

    @property
    def title(self):
        return f"Edit {self.place.name}"

    def field_for(self, name):
        if name == "name":
            return OwnName(label="Name", is_words=True, widget=box("For example: Box 13"), error_messages={"required": "Write the name."})
        if name == "numbers":   # in a box that keeps the lines of a column from Excel
            text = self.data.get(name) or in_words(self.now(name))
            is_long = len(text) > 80 or "\n" in text
            return Numbers(label="Vials", required=False, widget=forms.Textarea({
                "class": INPUT if is_long else ONE_LINE, "rows": 4 if is_long else 1, "placeholder": "For example: 1201 to 1300"}))
        return super().field_for(name)

    def now(self, name):
        place = self.place
        return {"name": place.name, "inside": way(place.names[:-1]), "numbers": place.ranges, "notes": place.notes}[name]

    def look(self, said, changed):
        if "numbers" in changed:
            self.look_at_numbers(said["numbers"])
        if self.edits and "inside" in changed and self.there.is_at(said["inside"], self.place):
            self.add_error("inside", "A place cannot be in itself.")
            return
        if {"name", "inside"} & changed and {"name", "inside"} <= said.keys():
            self.look_at_name(said["name"], steps_in(said["inside"]))
        super().look(said, changed)

    def look_at_name(self, name, around):
        """Whether there is one already that is called this, or nearly. `around` is what this one is in."""
        outside, its = self.there.called(way(around)), self.place if self.edits else None
        beside = {one.name: one for one in self.there.all.values() if one.inside_id == (outside and outside.pk) and one != its} if outside or not around else {}
        same = self.there.called(way([*around, name]))
        deeper = max(len(one.way) for one in self.there.inside(its)) - len(its.way) if its else 0   # the longest way on from here
        if wrong := storage.too_long(way([*around, name]), deeper):
            self.add_error("name", wrong)
        elif same and same != its:
            if its and len(self.there.inside(its)) == 1:
                self.same = same
                self.ask("name", format_html("{} is there already. The two become one place.", link_to(same)))
            else:
                self.add_error("name", format_html("{} is there already.{}", link_to(same), " Only a place with nothing in it can become one with it." if its else ""))
        elif nearly := storage.nearly_called(name, beside):
            self.ask("name", format_html("{} has nearly the same name.", link_to(beside[nearly[0]])))

    def look_at_numbers(self, ranges):
        if taken := self.there.with_some_of(ranges, but=self.place.pk if self.edits else None):
            count = how_many([one for _, its in taken for one in its])
            self.ask("numbers", format_html("In another place now: {}. {} will be here from now on.", format_html_join(
                ", ", "{} in {}", ((shown.ranges_in_words(its), link_to(place)) for place, its in taken)), are(count, "It", "They")))
        if how_many(ranges) > MANY:
            self.ask("numbers", f"That is {digit_groups_text(how_many(ranges))} vials.")

    def save(self, by):
        """Save it, and say what happened."""
        if not self.changed_data:
            return ""
        said, place = self.cleaned_data, self.place
        about = {"ranges": said["numbers"], "notes": said["notes"]}
        if self.same:
            storage.save(place.pk, by, name=place.name, inside=place.inside_id, **about)
            count, self.place = storage.join(place.pk, self.same.pk, by), self.same
            return f"{place.way} and {self.same.way} are one place now.{_also(count)}"
        storage.keep([said["inside"]], by)
        outside = Places().called(said["inside"])
        return f"Saved.{_also(storage.save(place.pk, by, name=said['name'], inside=outside and outside.pk, **about))}"


def _also(count):
    """How many vials say the new name now."""
    return f" {digit_groups_text(count)} vial{are(count, ' says', 's say')} the new name." if count else ""


class NewPlaceForm(PlaceForm):
    """One that is not there yet. It starts in another one; or as the next one `after` another one: Box 14, after Box 13."""
    edits = False
    title = "Add a place"
    ways_on = (("more", "Save, then one more"),)

    def __init__(self, inside=None, after=None, data=None):
        all_of_them, self.start = self.there.all, {}
        self.place = all_of_them.get(inside) or self.there.outside(all_of_them[after]) if after in all_of_them else all_of_them.get(inside)
        if data is None:   # what somebody sends is all theirs, and gets looked at
            self.start = self.there.next_after(all_of_them[after]) if after in all_of_them else {"inside": self.place.way} if self.place else {}
        AboutPlaces.__init__(self, data)

    def field_for(self, name):
        field = super().field_for(name)
        if name == "name":
            field.widget.attrs["autofocus"] = True
        return field

    def now(self, name):
        return self.start.get(name, [] if name == "numbers" else "")

    @property
    def then(self):
        return self.data.get("then", "")

    def save(self, by):
        said = self.cleaned_data
        text = way([*steps_in(said["inside"]), said["name"]])
        storage.add({text: said["numbers"]}, by, notes=said["notes"])
        self.place = Places().called(text)
        return f"{text} is on the list."

    def next_page(self):
        return f"{reverse('samples_storage_add')}?{urlencode({'after': self.place.pk})}" if self.then == "more" else super().next_page()


class RemovePlaceForm(AboutPlaces):
    """To remove a place is a page of its own, and that is the question already."""
    edits = False
    button, done = "Remove", "removed"

    def __init__(self, pk, data=None):
        self.place = self.there.one(pk)
        super().__init__(data)

    @property
    def title(self):
        return f"Remove {self.place.name}"

    @property
    def about(self):
        """What goes with it, and what stays."""
        gone = self.there.inside(self.place)
        ranges, others = storage.joined(chain.from_iterable(place.ranges for place in gone)), len(gone) - 1
        still = sum(times for text, times in written_before("storageLocation").items() if self.there.said.get(text) in gone)
        return " ".join(filter(None, (
            "The samples stay.",
            others and f"{are(others, 'The place', f'The {digit_groups_text(others)} places')} in it {are(others, 'goes', 'go')} too.",
            ranges and f"{are(how_many(ranges), 'Vial', 'Vials')} {shown.ranges_in_words(ranges)} {are(how_many(ranges), 'has', 'have')} no place by number then.",
            still and f"{digit_groups_text(still)} vial{are(still, ' says', 's say')} this place by name. That stays too, and is under “Not on the list yet” then.")))

    def save(self, by):
        gone, self.place = self.place, self.there.outside(self.place)
        storage.remove(gone.pk, by)
        return f"{gone.way} is removed."


# Many places at once

NOT_IN_WORDS = re.compile(r"[\d ,&#-]+")
AROUND_NUMBERS = {"to", "until", "through", "and", "vial", "vials"}
LONGEST_NUMBER = 6   # digits, of a box in a row of them


class ManyPlacesForm(AboutPlaces):
    """Places as lines: a way, and the numbers of its vials. People can write them, or copy them from a table in Excel."""
    edits = False
    title = "Add many places"
    button, done = "Add them", "added"
    if_right = "Click “Add them” again if that is right."
    sections = (("Places", "inside places"),)
    tips = (("A line for each place", "Write “:” between its name and its vials, like <strong>Box 13: 1201 to 1300</strong>. The vials can come later."),
            ("From Excel", "Copy the cells, and paste them here: a column for each step, and then one or two with the numbers."),
            ("Many of a kind", "<strong>Box 1 to 200: 1 to 20000</strong> makes 200 boxes with 100 vials each."), BY_NUMBER)

    def __init__(self, inside=None, data=None):
        self.place = self.there.all.get(inside)
        super().__init__(data)

    def field_for(self, name):
        if name == "inside":
            field = super().field_for(name)
            field.label = "All of them are in"
            return field
        return Lines(label="Places", error_messages={"required": "Write at least one place."}, widget=forms.Textarea({
            "class": f"{INPUT} font-mono", "rows": 12, "placeholder": "Box 13: 1201 to 1300\nBox 14: 1301 to 1400\nBox 15 to 20: 1401 to 2000"}))

    def now(self, name):
        return self.place.way if name == "inside" and self.place and not self.is_bound else ""

    def look(self, said, changed):
        if {"inside", "places"} <= said.keys():
            self.look_at_lines(*read_lines(said["places"], steps_in(said["inside"]), self.there))
        super().look(said, changed)

    def look_at_lines(self, wanted, wrong):
        self.wanted = wanted
        if wrong:
            more = [f"And {digit_groups_text(len(wrong) - FIRST_FEW)} more like these."] if len(wrong) > FIRST_FEW else []
            self.add_error("places", wrong[:FIRST_FEW] + more)
        elif not self.wanted:
            self.add_error("places", "All of these are on the list already.")
        else:
            self.ask("places", self.in_short())

    def in_short(self):
        """What it adds, with the first and the last ones: a mistake in the lines shows there."""
        vials, count = sum(map(how_many, self.wanted.values())), len(self.wanted)
        lines = [f"{text}{f': {shown.ranges_in_words(ranges)}' if ranges else ''}" for text, ranges in self.wanted.items()]
        return format_html("This adds {} place{}{}:{}", digit_groups_text(count), are(count, "", "s"), f" for {digit_groups_text(vials)} vial{are(vials, '', 's')}" if vials else "",
                           format_html_join("", ' <span class="block break-words">{}</span>', ((one,) for one in (lines if count < 6 else [*lines[:3], "…", lines[-1]]))))

    def save(self, by):
        new = len(storage.add(self.wanted, by))   # with what they are in
        self.place = Places().called(self.cleaned_data["inside"])
        return f"{digit_groups_text(new)} place{are(new, ' is', 's are')} new on the list." if new else "Saved."


def read_lines(text, around, there):
    """
    The places that are not there yet, or have no numbers yet, in these lines: ({the way to one: its ranges}, [what is wrong]). All of them are in
    `around`, the names of the steps to another place, or [].
    """
    wanted, wrong, given, line_of = {}, [], [], {}
    for line, said in enumerate(text.split("\n"), 1):
        try:
            for names, ranges in _in_a_line(said):
                its_way, *others = [way([*around, *names])] if around else there.meant(way(names))
                here, its = there.called(its_way), its_way.casefold()
                if others:
                    raise Unreadable(f"There are {len(others) + 1} places called “{way(names)}”. Write what it is in too.")
                if problem := storage.too_long(its_way):
                    raise Unreadable(problem)
                if its in line_of:
                    raise Unreadable(f"{its_way} is in line {line_of[its]} too.")
                if twice := in_both(ranges, given):
                    raise Unreadable(f"{shown.ranges_in_words(twice)} {are(how_many(twice))} in another place here too.")
                if here and here.ranges and ranges and here.ranges != ranges:
                    raise Unreadable(f"{here.way} is there already, with {shown.ranges_in_words(here.ranges)}.")
                for place, taken in there.with_some_of(ranges, but=here and here.pk):
                    raise Unreadable(f"{shown.ranges_in_words(taken)} {are(how_many(taken))} in {place.way} already.")
                line_of[its] = line
                for one in ranges:
                    insort(given, one)
                if not here or ranges and not here.ranges:
                    wanted[its_way] = ranges
        except Unreadable as problem:
            wrong.append(f"Line {line}: {problem}")
        if max(len(wanted), len(wrong)) > AT_MOST:
            return {}, [f"That is more than {digit_groups_text(AT_MOST)} places at once."]
    return wanted, wrong


def _says_which_vials(cell):
    """Whether there are numbers of vials in a cell, like "1201 to 1300", and not what a place is called."""
    text = cell.translate(shown.MARKS).casefold()
    return (text[0].isdigit() or text.startswith("vial") and any(map(str.isdigit, text))) and {*NOT_IN_WORDS.sub(" ", text).split()} <= AROUND_NUMBERS


def _with_its_number(name):
    """("Box ", "14") for "Box 14"."""
    without = name.rstrip(digits)
    return without, name[len(without):]


def _in_a_line(said):
    """
    [(the names of the steps to a place, its ranges)] in a line: nothing, one, or a row of them. The cells of Excel have tabs in between. There the
    first and the last vial can be in two cells, and a box can be called only 13.
    """
    if "\t" in said.strip():
        cells, numbers = [cell for cell in map(str.strip, said.split("\t")) if cell], []
        while len(cells) > 1 and len(numbers) < 2 and _says_which_vials(cells[-1]):
            numbers.insert(0, cells.pop())
        if len(numbers) == 2 and not all(map(str.isdigit, numbers)):
            cells.append(numbers.pop(0))
        name, numbers = storage.STEP.join(cells), " to ".join(numbers)
    else:
        name, numbers = said, ""
    if ":" in name and not numbers:
        name, _, numbers = name.rpartition(":")
    names, ranges = steps_in(name), read_numbers(numbers)
    if not names:
        if ranges:
            raise Unreadable("Write the name of the place before its vials.")
        return []
    if problem := storage.too_long(way(names)):
        raise Unreadable(problem)
    begin, _, end = names[-1].rpartition(" to ")   # "Box 14 to 20", "Box 14 to Box 20" or "Drawer A1 to A9"
    (name, first), (again, last) = _with_its_number(begin), _with_its_number(end)
    if not first or not last or max(len(first), len(last)) > LONGEST_NUMBER or not name.casefold().endswith(again.casefold()):
        return [(names, ranges)]
    count, vials = int(last) - int(first) + 1, how_many(ranges)
    if count < 2:
        raise Unreadable(f"In “{names[-1]}” the last number is not higher than the first.")
    if count > AT_MOST:
        raise Unreadable(f"“{names[-1]}” makes {digit_groups_text(count)} places.")
    if vials % count or len(ranges) > 1:
        raise Unreadable(f"{shown.ranges_in_words(ranges)} cannot be shared evenly by {digit_groups_text(count)} places.")
    each, start = vials // count, ranges[0][0] if ranges else 0
    return [([*names[:-1], f"{name}{int(first) + at:0{len(first)}}"], [[start + at * each, start + (at + 1) * each - 1]] if ranges else []) for at in range(count)]
