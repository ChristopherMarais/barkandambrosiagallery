"""
What the forms (forms.py) say about many edits at once (tables.py), as if somebody had typed each of them there.

Here nobody can answer a question of a form, so it is only written down: who saves the table all the same has answered it. Most of what is in
a table is the same for many samples, and that is looked at once. For that the fields that a form looks at together are kept together, and
every other one is looked at alone.
"""
from typing import NamedTuple

from django.utils.datastructures import MultiValueDict

from . import editing, places
from .forms import BeetleForm, VialForm
from .models import Event, Identification, Name, Sample, Update, Vial

TOGETHER = (("locality", *places.AROUND, *places.OF_ONE_SPOT), ("public", "public_day"), ("individualCount", "sex"))
ALONG = {"dateIdentified": ("eventDate",)}   # what else counts for a field, but is not said about the same thing


class Said(NamedTuple):
    """What a form makes of some texts."""
    changes: dict     # {a field: (what it is now, what it should be)}, only of what is different then. Empty when there are errors
    name: Name        # of the name that is among them, or None
    errors: dict      # {a box: (what is wrong, [what it could be instead], what it says in the database)}
    questions: dict   # the same, for what only looks like a mistake


class _InATable:
    """A form with only these boxes, and what goes together with them."""
    edits = False   # there is no page that brings anything back
    subject = {}

    def __init__(self, sample, boxes, fields):
        self.boxes, self.asked = boxes, {}
        self.sections = (("", " ".join(fields)),)
        super().__init__(sample, MultiValueDict())
        self.data = MultiValueDict({name: [boxes.get(name, self.as_typed(name))] for name in self.fields})

    @property
    def changed_data(self):
        return [name for name in self.fields if name in self.boxes]

    to_save = changed_data

    def ask(self, name, question, *instead, hint=""):
        self.asked.setdefault(name, (str(question), [*map(str, instead)], self.as_text(name)))   # like in a form, the first one counts

    def as_text(self, name):
        return str(self.as_typed(name) or "")

    def outcome(self):
        if self.is_valid():
            changes = {field: change for field, change in self.changes().items() if change[0] != change[1]}
            return Said(changes, changes.get("scientificName") and self.its_name, {}, self.asked)
        errors = {name: (" ".join(errors), [*map(str, self.meant(name))], self.as_text(name)) for name, errors in self.errors.items()}
        return Said({}, None, errors, {name: asked for name, asked in self.asked.items() if name not in errors})


class _Vial(_InATable, VialForm):
    def look_at_place(self, said, changed):
        if "locality" in self.fields:
            super().look_at_place(said, changed)

    def look_at_event(self, said, changed):
        """That two events become one is no mistake here: people correct many so that they do."""


class _Beetle(_InATable, BeetleForm):
    pass


class Judge:
    """Looks at each different thing once. Nothing may be saved in between."""

    def __init__(self):
        self.known = {}   # {(what is said, what is there now): the Said}

    def look(self, table, sample, boxes):
        """
        What to say about these boxes, {a field of the form: the text in it}, for this sample or (`table`) for the vial that it is in. All
        of it as one Said.
        """
        changes, name, errors, questions = {}, None, {}, {}
        for fields in _apart(boxes):
            its = {field: boxes[field] for field in fields if field in boxes}
            now = tuple(_now(sample, field) for field in (*fields, *(other for field in fields for other in ALONG.get(field, ()))))
            what = table, fields, tuple(its.items()), now
            if what not in self.known:
                self.known[what] = (_Vial if table == Update.VIAL else _Beetle)(sample, its, fields).outcome()
            said = self.known[what]
            changes, name, errors, questions = changes | said.changes, name or said.name, errors | said.errors, questions | said.questions
        return Said(changes, name, errors, questions)


def _apart(boxes):
    """The groups of fields that these boxes are looked at in."""
    left = dict.fromkeys(boxes)
    for group in TOGETHER:
        if not left.keys().isdisjoint(group):
            yield group
        left = {field: None for field in left if field not in group}
    yield from ((field,) for field in left)


def _now(sample, field):
    """What it says in the database, to see whether two are the same."""
    if field in ("public", "public_day"):
        return sample.vial.public_from
    vial = sample.vial
    thing = {Event: vial.event, Vial: vial, Sample: sample, Identification: sample.current or Identification()}[editing.TABLE_OF[field]]
    return getattr(thing, field)
