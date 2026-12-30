"""
What somebody edited here, and a new copy of the lab's database (docs/samples.md, "When both sides were edited").

Until the switch day the lab works at its own site, and here people correct what is written about its samples. A load makes all samples
again from the lab's rows, so what was edited here has to go back into them. For each value that somebody edited there are three to look
at: what the lab said in the copy before this one (`was`), what it says in this one (`lab`), and what it says here (`here`).

    lab is still the same as was         only we changed it: here stays
    here is the same as was, or as lab   there is nothing to keep
    all three are different              both sides changed it, and a person decides: a question

What the lab said before is read again from its rows of that time, by all the rules that this copy is read by. So a new rule, or another
way of writing, is not taken for something that the lab changed. Nor is what came from here: the lab can load what was edited here into
its own site (old_site.py), and then the next copy has it.

Nothing is kept twice: which values somebody edited here is what the updates say (models.Update), and what they are now is in the samples.
"""
from collections import Counter, defaultdict
from copy import copy
from hashlib import sha256
from typing import NamedTuple

from django.db.models import Case, Value, When
from django.utils import timezone

from beetlesgallery.beetles_app.player_names import shown_name

from . import names, shown
from .at_the_lab import FROM_HERE, RECORDS, letters, one_line
from .editing import AGAIN, OF_AN_IDENTIFICATION, OF_ITS_VIAL, TABLE_OF, readable
from .models import Event, Identification, Load, Name, Project, Sample, Update, Vial
from .rows import rows_with

FIRST_HERE = 1_000_000   # the first id of what is made here, in tables where the lab's own numbers are ids too (migration 0002)
HERE, LAB = "here", "lab"   # the answers to a question

OF_A_VIAL = {*OF_ITS_VIAL}
OF_A_SAMPLE = {"individualCount", "sex", "lifeStage", "occurrenceRemarks", "associatedOccurrences"}
# One thing together: the name that one person gave and the day of another is something that nobody has said
WHO_SAYS_WHAT = ("scientificName", "identifiedBy", "dateIdentified")
ABOUT_IT = {*OF_AN_IDENTIFICATION} - {"taxon", *WHO_SAYS_WHAT}   # the species follows from the name
REMOVED = "removed"
FEW = 5   # places that a question names


class Thing(NamedTuple):
    """A vial or a beetle that somebody edited here, as it is made now."""
    table: str    # Update.VIAL or Update.BEETLE
    number: int   # its id
    place: list   # ["vial", its number] or ["record", its number], for a link to it
    rows: list    # the lab's rows of it, in this copy
    had: dict     # {a field: all that somebody here ever wrote in it}

    @property
    def is_from_here(self):
        """The lab has it from us, and nobody has touched it there since."""
        return all(row.values.get("editedByUser") == FROM_HERE for row in self.rows)

    def ever_said(self, field, was, lab):
        """Whether somebody here once wrote the same that is new at the lab, so the lab can have it from us."""
        return all(after in self.had.get(name, ()) for name, (_, after) in changed(field, was, lab).items())


class EditedHere:
    """All that somebody edited here. Make it before anything else of a load: it reads what is here now."""

    def __init__(self, answers):
        """`answers` is what somebody decided about the questions: {the key of one: HERE or LAB}."""
        self.answers = answers
        self.stays = Counter()   # {a field in words: how many times what it says here stays}
        self.differ = set()      # the records of which something stays, so the lab does not have it
        self.questions = {}      # {its key: the question}
        self.decided = defaultdict(dict)   # what the answers change: {(the table, which one): {a field: [before, after]}}
        self.no_place = []       # [the place, its fields, its first record] of vials that were edited, but the lab put their beetles in others
        self.gone = []           # the places of what was edited, but is not in the lab's database any more
        self.fields = {Update.VIAL: defaultdict(dict), Update.BEETLE: defaultdict(dict)}   # {which one: {a field: its last update}}
        self.had = {table: defaultdict(lambda: defaultdict(set)) for table in Update.HERE}   # {which one: {a field: all that people here wrote}}
        copies = {*Load.objects.filter(kind=Load.Kind.COPY).values_list("pk", flat=True)}   # updates with one of these are answers
        for update in Update.objects.filter(table__in=Update.HERE).select_related("by").order_by("made_at", "pk"):
            if update.table == Update.VIAL:
                edited = OF_A_VIAL & update.values.keys()
            else:   # who looked at a beetle again did not edit what the lab said about it
                edited = ({AGAIN} if AGAIN in update.values else OF_A_SAMPLE | ABOUT_IT | {*WHO_SAYS_WHAT}) & update.values.keys()
            edited |= {REMOVED} if update.kind in (Update.Kind.GONE, Update.Kind.BACK) else set()
            if edited:
                self.fields[update.table][update.number].update(dict.fromkeys(edited, update))
            for field in edited & update.values.keys() if update.load_id not in copies else ():
                self.had[update.table][update.number][field].add(update.values[field][1])

        self.own = defaultdict(list)   # {a record: what people here said that it is}
        for one in Identification.objects.filter(pk__gte=FIRST_HERE).order_by("pk"):
            self.own[one.sample_id].append(one)
        beetles = {*self.fields[Update.BEETLE], *self.own}
        self.is_empty = not beetles and not self.fields[Update.VIAL]
        if self.is_empty:
            return
        self.vials = Vial.objects.select_related("event", "project").in_bulk(self.fields[Update.VIAL])
        self.samples = Sample.objects.in_bulk(beetles)
        self.said = Identification.objects.in_bulk(beetles)   # the lab's own: those have the number of their record
        self.were_in, self.numbers, self.records = {}, {}, defaultdict(list)
        for record, vial, number in Sample.objects.order_by("pk").values_list("pk", "vial_id", "vial__number"):
            self.were_in[record] = vial
            self.records[vial].append(record)
            if number:
                self.numbers[number] = vial
        self.rows = rows_with(RECORDS, beetles.union(*(self.records[vial] for vial in self.vials)))
        named = {one.name_id for one in (*self.said.values(), *(one for some in self.own.values() for one in some))}
        self.called = dict(Name.objects.filter(pk__in=named).values_list("pk", "name"))
        self.became = defaultdict(list)   # {a vial that somebody edited: its id now. More than one when the lab has divided it}

    def read_by(self, making):
        """By which rules this copy is read (loading.Making). What the lab said before is read by the same."""
        self.making, self.before, self.instead = making, making.without_a_word(), {}

    # Back into what is made from the lab's rows

    def into_vial(self, event, vial, rows):
        """Put what was edited here into a vial and its event, as they are made from these rows of this copy."""
        its = None if self.is_empty else self.which(vial.number, [row.number for row in rows])
        if its not in self.fields[Update.VIAL] or its not in self.vials:
            return
        here, old_rows = self.vials[its], [self.rows[record] for record in self.records[its] if record in self.rows]
        if not old_rows:   # it was not from the lab, so there is nothing that it said there before
            return
        self.became[its].insert(0 if vial.number and vial.number == here.number else len(self.became[its]), vial.pk)
        was_event, was_vial, _ = self.before.vial(old_rows)
        thing = Thing(Update.VIAL, vial.pk, self.place(here), rows, self.had[Update.VIAL][its])
        if all(row.gone_since for row in rows) and not all(row.gone_since for row in old_rows):
            self.gone.append(thing.place)
        for field, update in self.fields[Update.VIAL][its].items():
            was, lab, now = (was_event, event, here.event) if TABLE_OF[field] is Event else (was_vial, vial, here)
            if self.keeps(field, *(value_of(one, field) for one in (was, lab, now)), thing, update):
                setattr(lab, field, getattr(now, field))

    def place(self, vial):
        """Where to find it on this site: as long as the copy is not loaded that is not where it will be."""
        return ["vial", vial.number] if vial.number else ["record", self.records[vial.pk][0]]

    def which(self, number, records):
        """
        The vial of ours that has become this one: the one that its beetles were in, because what somebody edited is about those, also when
        the lab has given them another number since. When they come from more than one vial it is the one with this number.
        """
        were_in = {self.were_in[record] for record in records if record in self.were_in}
        if len(were_in) > 1:
            were_in &= {self.numbers.get(number)}
        return were_in.pop() if were_in else None

    def into_beetle(self, sample, said, row):
        """
        The same for a beetle in it, and for what it is said to be: an Identification, or None. Returns all that it was ever said to be,
        also by people here.
        """
        number = sample.pk
        own, fields = self.own.get(number, []), self.fields[Update.BEETLE].get(number, {})
        if not (own or fields) or number not in self.rows:
            return [said] if said else []
        here, before = self.samples[number], self.rows[number]
        was, was_said = self.before.beetle(before, self.before.reader.read(number, before.values))
        thing = Thing(Update.BEETLE, number, ["record", number], [row], self.had[Update.BEETLE][number])
        for field in fields.keys() & OF_A_SAMPLE:
            if self.keeps(field, *(getattr(one, field) for one in (was, sample, here)), thing, fields[field]):
                setattr(sample, field, getattr(here, field))
        if REMOVED in fields and bool(before.gone_since) == bool(row.gone_since) != bool(here.gone_since):
            sample.gone_since = here.gone_since
            self._it_stays("Removed" if here.gone_since else "Put back", thing)
        elif sample.gone_since and not before.gone_since and not here.gone_since:
            self.gone.append(thing.place)

        # What it is. `said` has the number of the record, also when it is what somebody here made of that. `own` are next to it
        was_said, now_said, said = (one or Identification() for one in (was_said, self.said.get(number), said))
        lab_said, current = who_says_what(said), next((one for one in own if one.is_current), None)
        if current and mean_the_same(WHO_SAYS_WHAT, lab_said, who_says_what(current)):   # the lab has it from here
            for field in ABOUT_IT - fields.keys():
                setattr(current, field, getattr(current, field) or getattr(said, field))
            said = now_said   # what the lab said before that is worth more than the same thing twice
        else:
            for field in fields.keys() & ABOUT_IT:
                if self.keeps(field, *(getattr(one, field) for one in (was_said, said, now_said)), thing, fields[field]):
                    setattr(said, field, getattr(now_said, field))
            update = next((fields[field] for field in WHO_SAYS_WHAT if field in fields), None)
            is_news = lab_said != who_says_what(was_said) and not thing.is_from_here
            if update and not (current and is_news) and self.keeps(   # else which of the two counts is question enough
                    WHO_SAYS_WHAT, who_says_what(was_said), lab_said, who_says_what(now_said), thing, update):
                for field in WHO_SAYS_WHAT:
                    setattr(said, field, getattr(now_said, field))
                if now_said.name_id is None or now_said.name_id != said.name_id:   # else it is the lab's number for it, and we follow that
                    said.name_id, said.taxon_id = self.name_of(now_said)
            if current:
                current.is_current = self.keeps(WHO_SAYS_WHAT, who_says_what(was_said), lab_said, who_says_what(current), thing,
                                                fields.get(AGAIN, update), is_next_to_it=True)
        for one in own:
            one.name_id, one.taxon_id = self.name_of(one)
        if not any(getattr(said, field) for field in (*WHO_SAYS_WHAT, *ABOUT_IT)):
            if own and not any(one.is_current for one in own):
                own[-1].is_current = True
            return own
        said.pk, said.sample_id = number, number
        said.is_current = not any(one.is_current for one in own)
        return [said, *own]

    def name_of(self, said):
        """
        (the Name, the species) of what people here said that it is. When the lab has given the number of that name to another one since,
        it gets a number of ours: they meant the name.
        """
        number = said.name_id
        if number in self.called and letters(self.called[number]) != letters(self.making.names[number].name):
            if number not in self.instead:
                self.instead[number] = names.keep(names.typed_here(self.called[number]))
                self.making.names[self.instead[number].pk] = self.instead[number]
            number = self.instead[number].pk
        name = self.making.name(number, said.scientificName)
        return name.pk, name.taxon_id

    def keeps(self, field, was, lab, here, thing, update, is_next_to_it=False):
        """
        Whether what it says here stays. When both sides have changed it that is a question, and until somebody has answered, it stays as
        well. `is_next_to_it`: somebody here looked at the beetle again, so what they said is there beside what the lab says, whatever
        happens. Which of the two counts is a question only when the lab says something else than before.
        """
        if not is_next_to_it:
            if here == lab:
                return False
            if here == was and not thing.is_from_here and not thing.ever_said(field, was, lab):   # else somebody put it back the way it was
                return False
        label = "Identification" if field is WHO_SAYS_WHAT else shown.OURS[field]
        if lab != was and not thing.is_from_here and not mean_the_same(field, lab, here):
            said = [in_words(field, value) for value in (was, lab, here)]
            key = sha256(repr((label, *said)).encode()).hexdigest()[:16]
            if key not in self.questions:
                self.questions[key] = {
                    "key": key, "field": label, "was": said[0], "lab": said[1], "here": said[2], "answer": self.answers.get(key), "count": 0,
                    "where": [], "by_lab": self._who_at_the_lab(thing.rows), "by_here": who_and_when(update)}
            question = self.questions[key]
            question["count"] += 1
            question["where"] += [thing.place] if len(question["where"]) < FEW else []
            if question["answer"]:   # what is there from now on, after what the other side made of it
                before, after = (here, lab) if question["answer"] == LAB else (lab, here)
                self.decided[thing.table, thing.number] |= changed(field, before, after)
            if question["answer"] == LAB:
                return False
            if not question["answer"]:   # nothing is loaded before there is one
                return True
        self._it_stays(label, thing)
        return True

    def _it_stays(self, label, thing):
        self.stays[label] += 1
        self.differ.update(row.number for row in thing.rows)

    def _who_at_the_lab(self, rows):
        last = max(rows, key=lambda row: str(row.values.get("dateLastModified") or "")).values
        who = self.before.reader.person(one_line(last.get("editedByUser")))
        return ", ".join(filter(None, (who, shown.day(str(last.get("dateLastModified") or "")[:10]))))

    # When everything is made

    def finish(self, load):
        """What the report says about it. And the updates here go along with what they are about."""
        if not self.is_empty:
            self._take_updates_along()
            Update.objects.bulk_create(Update(table=table, number=number, kind=Update.Kind.UPDATED, values=values, load=load, by=load.by)
                                       for (table, number), values in self.decided.items())
        questions = sorted(self.questions.values(), key=lambda one: (-one["count"], one["field"], one["key"]))
        return {"questions": questions, "edited": {
            "stays": self.stays.most_common(), "no_place": self.no_place, "gone": self.gone, "differ": sorted(self.differ)}}

    def _take_updates_along(self):
        """
        An update knows a vial by its id, and that can be another one now. When the lab has divided a vial, each part of it has all of the
        updates. When its beetles are in other vials now, they go to the first of those.
        """
        for pk, vial in self.vials.items():
            if pk not in self.became and self.records[pk]:   # an empty one was not from the lab
                first = self.records[pk][0]
                fields = sorted(shown.OURS[field] for field in self.fields[Update.VIAL][pk])
                self.no_place.append([self.place(vial), fields, first])
                Update.objects.filter(table=Update.VIAL, number=pk).update(table=Update.BEETLE, number=first)
        divided, parts = {old: new[1:] for old, new in self.became.items() if new[1:]}, []
        for update in Update.objects.filter(table=Update.VIAL, number__in=divided).order_by("pk"):
            for new in divided[update.number]:
                part = copy(update)
                part.pk, part._state.adding, part.number, part.once = None, True, new, None
                parts.append(part)
        if others := {old: new[0] for old, new in self.became.items() if new[0] != old}:
            Update.objects.filter(table=Update.VIAL, number__in=others).update(   # all at once: one can get the id of another
                number=Case(*(When(number=old, then=Value(new)) for old, new in others.items())))
        Update.objects.bulk_create(parts)


def unanswered(report):
    """How many questions somebody still has to answer before the file can be loaded."""
    return sum(question["answer"] is None for question in report.get("questions", ()))


def value_of(thing, field):
    """A project as its number: to compare two of them there is no need to read them."""
    return thing.project_id if field == "project" else getattr(thing, field)


def who_says_what(said):
    return tuple(getattr(said, field) for field in WHO_SAYS_WHAT)


def who_and_when(update):
    """Who saved an update here, and on which day."""
    by = update and update.by and shown_name(update.by.username)
    return ", ".join(filter(None, (by, update and shown.day(timezone.localdate(update.made_at).isoformat()))))


def mean_the_same(field, one, other):
    """The same text with other capitals or spaces is no question. Nor are two days that are over, when it is about who can see it."""
    if field is WHO_SAYS_WHAT:
        return all(map(mean_the_same, WHO_SAYS_WHAT, one, other))
    if field == "public_from":
        today = timezone.now().date()
        return one == other or None not in (one, other) and max(one, other) <= today
    return one == other or isinstance(one, str) and isinstance(other, str) and letters(one) == letters(other)


def kept(field, value):
    """The way an update keeps it."""
    return readable(value and Project.objects.get(pk=value) if field == "project" else value)


def in_words(field, value):
    if field is WHO_SAYS_WHAT:
        return ", ".join(filter(None, map(in_words, WHO_SAYS_WHAT, value)))
    return shown.in_words(field, kept(field, value))


def changed(field, before, after):
    """{field: [what it was, what it became]}, for an update."""
    fields = zip(WHO_SAYS_WHAT, before, after) if field is WHO_SAYS_WHAT else [(field, before, after)]
    return {name: [kept(name, old), kept(name, new)] for name, old, new in fields if old != new}
