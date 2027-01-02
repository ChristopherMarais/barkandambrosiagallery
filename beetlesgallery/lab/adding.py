"""
Many new samples at once (docs/samples.md): a table that somebody uploads on Data, from the switch day on (editing.py).

Each row is one kind of beetle. It gets a new vial with the next free number, unless it says something else in "vialNumber":

  - 4711: the vial with this number. When that is not here yet, it is a new one.
  - "new 1": the same new vial for all rows that say so.
  - "pin": no vial, and no number. Each such row is a pin of its own.

What is said about a vial, or its collecting event, goes for all beetles in it, so one row is enough to say it. The forms look at it as if somebody
had typed it there (judging.py), and editing.py saves it like anything else that is new.

People upload a file more than once: with new rows below those of last week, or with the numbers that their vials got. What is here already is left
out. For that each sample keeps the key of the row that made it. The same row makes a second one only when the table is undone (undoing.py).
"""
import gzip
import json
import re
from collections import Counter, defaultdict
from datetime import timedelta
from functools import partial
from itertools import chain
from typing import NamedTuple
from uuid import UUID, uuid5

from django.db import connection
from django.db.models import Max
from django.utils import timezone

from . import editing, files, links, locking, sheets, shown, storage
from .at_the_lab import letters
from .cells import (
    AT_ONCE, CLEAR, DAYS, EPITHET, FEW, GENUS, GIVEN, HALVES, LABELS, LISTED, NO_EDIT, ONLY_TO_READ, RECORD, SPECIES, THE_SAME, VIAL,
    Cell, Table, a_number, agree, column_called, columns_of, day_alone, is_of_the_lab, leads_to, meaning, no_value, now_in, table_of, texts_of)
from .darwin_core import with_a_sex
from .editing import NEXT, OWNER
from .forms import EXAMPLES, FAR, MOST, BeetleForm, NewVialForm, VialForm, fingerprint
from .loading import Unusable
from .merging import unanswered
from .models import Event, Identification, Load, Project, Sample, Update, Vial
from .noticing import notice
from .remembering import remembering
from .table import COLUMNS
from .tables import packed, wait
from .visible import read, visible_samples, with_everything

TO_FILL = [column for column in COLUMNS if column not in ONLY_TO_READ | NO_EDIT]
IN_COLUMNS = {"numbered": (), "number": (VIAL,), "coordinates": HALVES, "public_day": ()}   # what a form asks in another way than a table
SECTIONS = {title: [[column for field in fields.split() for column in IN_COLUMNS.get(field, (field,))] for fields in some]
            for title, *some in (*BeetleForm.sections, *VialForm.sections)}   # {a title of the forms: [its columns, those that are rarely filled in]}
HOW = EXAMPLES | {   # what to write in them
    VIAL: "Empty: a new vial with the next free number. “new 1” in two rows: the same new vial. “pin”: no vial.",
    SPECIES: "For example: Xyleborus affinis, or only the genus", "individualCount": "For example: 3", "public": "yes, no, or from 14 Jun 2030",
    **{column: f"For example: {EXAMPLES[column]}" for column in ("sex", "lifeStage", "eventDate", "dateIdentified")},
    **{column: f"For example: {half}" for column, half in zip(HALVES, EXAMPLES["coordinates"].split(", "))},
    **{column: f"{EXAMPLES[column]}. Empty: what most vials say" for column in OWNER}}
ABOUT = {column: (LABELS[column], HOW.get(column, "")) for column in TO_FILL}
ITS_KEY = UUID("5f0c8f8e-8f0b-4f4e-9d53-6d1c7b1f3b6a")   # any one that stays the same: it tells these keys from all others that are made of a text

# What can be in "vialNumber", without capitals
A_NEW_ONE = re.compile(r"(?:(?:an? |the )?(?:new|next)(?: free)?(?: (?:vial|tube)s?)?(?: number| one)?)?")
NO_VIAL = re.compile(r"no|none|no (?:vial|tube)|pinned|(?:on )?(?:an? )?(?:new )?(?:pin|slide)s?")
SHARED = re.compile(r"new(?: (?:vial|tube))?(?:[ :#_.-]+([^ :#_.-].*)|(\d+))")
A_LABEL = re.compile(r"[^\d]*\d.*|[a-z]{1,2}")   # each other word can be a remark: "new jar", "new (see notes)"
A_NUMBERED_PIN = re.compile(r"(?:new )?(?:pin|slide)s?(?:[ :#_.-]*\d.*|[ :#_.-]+[a-z])")
LONGEST = 100   # letters: anything longer is a note

CLOSED = "New samples are entered at the lab's own site until the switch day."
NO_HEADINGS = "There is no row with headings that we know at the top. Start from the empty table on Data."
THE_LABS_OWN = "This is a table of the lab's own site. Those samples come here with its whole database, and not as new ones."
WITH_A_RECORD = "New samples get their record number here, so leave this empty. For samples that are here already there is “Edit many samples”."
NOT_A_NUMBER = "This is not the number of a vial. Leave it empty for a new vial, or write “pin” for a beetle without one."
WHICH_NEW_ONE = "Leave it empty for a new vial. For a new one that more rows are about, write “new 1” in each of them."
WHICH_PIN = "Pins and slides have no number here. Write “pin” in every row for one."
IS_HERE = "This vial is here already, and says something else. Leave the cell empty, or correct the vial with “Edit many samples”."
LATELY = timedelta(days=30)   # after a table is saved, somebody corrects a mistake in it
NEARLY = 2                    # fields, at most, that a correction like that is about
AMONG = 50                    # samples that a row is compared with for that
A_FEW = 5                     # samples that are alike in the tables of one person: next week's catches from the same traps
NEARLY_ALL = .8               # of both tables, for a file with another name
A_COPY = re.compile(r"(?<=[^\W_]|\))(?:[ _.-]*\(\d+\)|[ _.-]+(?:copy|corrected|correction|fixed|final|new|v\d+))$")   # "catches (1)", "catches - Copy", "catches_v2"


def receive(name, data, by):
    """Keep a file with new samples, and put the check in the queue."""
    if not editing.entered_here():
        raise Unusable(CLOSED)
    return wait(Load.Kind.NEW, name, data, {}, by)


def columns_to_fill_in():
    """The columns of the table that people fill in: first what is often filled in, in the order of the forms."""
    often, rarely = zip(*SECTIONS.values())
    return [*dict.fromkeys([VIAL, *chain(*often), *chain(*rarely)])]


def columns_in_words():
    """[(a title of the forms, [(a column, what it is, what to write)])], for the window to upload a table."""
    return [(title, [(column, *ABOUT[column]) for some in its for column in some if column != VIAL]) for title, its in SECTIONS.items()]


# 1. What is in the file

def _are_headings(line):
    return len({*map(column_called, line)} - {None}) > 1   # one can be there by chance


def _rows_of(load):
    """([its line, {a column: the text}] of the rows that say something about a sample, what the report says about all else in the file)"""
    rows, notes, about = [], {}, {"rows": 0, "hidden": 0, "not_known": Counter(), "read_only": Counter()}
    try:
        headings, lines = sheets.read(*files.opened(bytes(load.content)), _are_headings, notes)
        if headings is None:
            raise Unusable(NO_HEADINGS)
        if is_of_the_lab(headings):
            raise Unusable(THE_LABS_OWN)
        columns = columns_of(headings)
        for line, texts in lines:
            cells = texts_of(line, texts, headings, columns, about["not_known"])
            cells = _with_a_name({column: text for column, text in cells.items() if text and (text != CLEAR or column in OWNER)})
            not_used = [column for column in cells if column in ONLY_TO_READ | NO_EDIT - {RECORD}]
            about["rows"] += 1
            about["hidden"] += line in notes["hidden"]
            about["read_only"].update(not_used)
            rows.append([line, {column: text for column, text in cells.items() if column not in not_used}])
    except (files.Unknown, sheets.Unreadable) as problem:
        raise Unusable(str(problem)) from problem
    if not rows:
        raise Unusable("There are no rows under the headings.")
    return rows, about | {
        "headings": {column: heading.strip() for column, heading in zip(columns, headings) if column}, "not_known": [*about["not_known"]],
        "read_only": [[LABELS[column], count] for column, count in about["read_only"].most_common()], "sheets": notes["sheets"], "letters": notes["letters"]}


def _with_a_name(cells):
    """Many people have the genus in a column of its own, and only the second part of the name in the other one."""
    genus, name, epithet = (cells.get(column, "") for column in (GENUS, SPECIES, EPITHET))
    if not genus or GIVEN in cells or name[:1].isupper():
        return cells
    used = {GENUS} if name else {GENUS, EPITHET}
    return {column: text for column, text in cells.items() if column not in used} | {SPECIES: f"{genus} {name or epithet}".strip()}


# 2. What the rows are about

class _Row(NamedTuple):
    """What a row says: {a column: its Cell}."""
    line: int
    of_vial: dict
    of_beetle: dict


class _Vial:
    """One that rows are about. A new one, or `here` already with these beetles in it."""

    def __init__(self, number):
        self.number, self.here, self.beetles = number, None, []
        self.rows = []   # all that are about it
        self.new = []    # the ones that add a beetle to it

    @property
    def line(self):
        """It is called after its first row."""
        return self.rows[0].line

    @property
    def is_new_with(self):
        """The number that somebody gave a new one, or None."""
        return None if self.here or self.number == NEXT else self.number


class _New(Table):
    """What the rows add. Which vial or beetle something is about, is the line of its (first) row."""

    def __init__(self, load):
        super().__init__(load)
        self.vials = []      # the _Vials, in the order of the rows
        self.no_beetle = 0   # rows that say nothing about one
        self.left_out = {}   # {the line of a row that is here already: its record}
        self.keys = {}       # {the line of a row that is not: the key of what it makes}
        self.same_as = {}    # {the line of a row: the one before it that says exactly the same}
        self.shared = {}     # {what a new vial for more than one row is called: the first cell that says so}

    def take(self, rows):
        """Which rows are about the same vial, what they say about it, and which of them are here already."""
        vials = {}
        for line, cells in rows:
            for column, why in [(column, why) for column, text in cells.items() if (why := no_value(text))]:
                self.errors.add(Cell(line, column, cells.pop(column)), WHICH_NEW_ONE if column == VIAL and why == THE_SAME else why)
            if RECORD in cells:
                self.errors.add(Cell(line, RECORD, cells.pop(RECORD)), WITH_A_RECORD, text="")
            if cells.keys() - {VIAL}:
                number, same = self._its_vial(Cell(line, VIAL, cells.pop(VIAL, "")))
                vials.setdefault(same, _Vial(number)).rows.append(_Row(line, *(
                    {column: Cell(line, column, text) for column, text in cells.items() if table_of(column) == about} for about in (Update.VIAL, Update.BEETLE))))
            else:
                self.no_beetle += 1
        self.vials = [*vials.values()]
        self._find_what_is_here()
        for vial in self.vials:
            # A row can be about the vial alone. When all rows of a new one are, there is a beetle in it that nobody knows anything about
            vial.new = [row for row in vial.rows if row.of_beetle] or ([] if vial.here else vial.rows[:1])
            self.no_beetle += len(vial.rows) - len(vial.new)
        self._leave_out()
        self.vials = [vial for vial in self.vials if vial.new or vial.here and self.cells[Update.VIAL].get(vial.line)]

    def _its_vial(self, cell):
        """(The number of its vial, NEXT, or None for a pin or a slide; something that is the same for all rows about that one)"""
        text = " ".join(cell.text.casefold().split())
        alone = "row", cell.line
        if len(text) > LONGEST:
            self.errors.add(cell, NOT_A_NUMBER)
        elif A_NEW_ONE.fullmatch(text):
            return NEXT, alone
        elif NO_VIAL.fullmatch(text):
            return None, alone
        elif A_NUMBERED_PIN.fullmatch(text):   # which one that is, nobody can see here
            self.errors.add(cell, WHICH_PIN, ["pin"])
        elif called := shared_by(text):
            self.shared.setdefault(called, cell)
            return NEXT, ("new", called)
        elif (number := a_number(cell.text, VIAL)) and number <= MOST:
            return number, ("number", number)
        elif text.startswith("new "):
            self.errors.add(cell, WHICH_NEW_ONE)
        else:
            self.errors.add(cell, NOT_A_NUMBER, [f"new {cell.text}"] if text[0].isalpha() and shared_by(f"new {text}") else [])
        return NEXT, alone

    def _find_what_is_here(self):
        given = {vial.number: vial for vial in self.vials if vial.number not in (NEXT, None)}
        for number, here in Vial.objects.select_related("event", "project").in_bulk(given, field_name="number").items():
            given[number].here = here
        there = visible_samples(self.load.by).filter(vial__number__in=[number for number, vial in given.items() if vial.here]).order_by("pk")
        for sample in read(with_everything(there)):
            given[sample.vial.number].beetles.append(sample)

    # What is here already

    def _leave_out(self):
        """A row is here already when it made something before, or when what it says is in the vial. All that the others say goes into `cells`."""
        saved = self._saved_before()
        for vial in self.vials:
            its = [saved[row.line] for row in vial.new if row.line in saved]
            vial.new = [row for row in vial.new if row.line not in saved]
            if its and not vial.here:
                self._is_apart(vial, its[0])
            for row in vial.rows if vial.new or vial.here else ():
                for cell in row.of_vial.values() if row.line not in saved else ():
                    self.take_cell(vial.line, cell)
            left = [sample for sample in vial.beetles if sample.pk not in its]
            for row in sorted(vial.new, key=lambda row: -len(row.of_beetle)):   # the one that says most first
                if same := next((sample for sample in left if self._is(sample, row.of_beetle)), None):
                    left.remove(same)
                    saved[row.line] = same.pk
            vial.new = [row for row in vial.new if row.line not in saved]
            for row in vial.new:
                for cell in row.of_beetle.values():
                    self.take_cell(row.line, cell)
        self.left_out = dict(sorted(saved.items()))

    def _saved_before(self):
        """
        {the line of a row: the record that it made before}, and the keys of all others. Rows that say exactly the same are counted: the third one is
        new when there were two. A number that people wrote into the file after its vial got it is no difference.
        """
        said, first, rows = {}, {}, [(vial, row) for vial in self.vials for row in vial.new]
        for vial in self.vials:
            of_vial = {column: meaning(column, cell.text) for row in reversed(vial.rows) for column, cell in row.of_vial.items()}   # the first row counts
            for row in vial.new:
                about = of_vial | {column: meaning(column, cell.text) for column, cell in row.of_beetle.items()}
                said[row.line] = [json.dumps([number, about], sort_keys=True) for number in ((vial.number, NEXT) if vial.here else (vial.number,))]
                if (before := first.setdefault(said[row.line][0], row.line)) != row.line:
                    self.same_as[row.line] = before
        times = Counter(one for its in said.values() for one in its)
        keys = {uuid5(ITS_KEY, f"{one} {time}"): one for one, count in times.items() for time in range(count)}
        there, order = {}, [*keys]
        for start in range(0, len(order), AT_ONCE):
            there |= Update.objects.filter(once__in=order[start:start + AT_ONCE]).values_list("once", "number")
        records, free, saved = defaultdict(list), defaultdict(list), {}
        for key, one in keys.items():
            (records if key in there else free)[one].append(there.get(key, key))
        for vial, row in sorted(rows, key=lambda its: its[0].here is None):   # first those that say which vial it is
            own, *as_new = said[row.line]
            in_it = {sample.pk for sample in vial.beetles}
            before = records[own][:1] or [record for one in as_new for record in records[one] if record in in_it][:1]
            if before:
                saved[row.line] = before[0]
                for some in (records[one] for one in said[row.line]):
                    if before[0] in some:
                        some.remove(before[0])
            else:
                self.keys[row.line] = free[own].pop(0)
        return saved

    def _is_apart(self, vial, record):
        """Some rows of a vial that has no number in the table are saved already, and the others are not. Those need the number that it got."""
        there = Sample.objects.values_list("vial__number", flat=True).get(pk=record)
        for row in vial.new:
            cell = Cell(row.line, VIAL, "new")
            if there:
                self.errors.add(cell, f"Other rows of this vial are saved already, as vial {there}. Write that number here.", [there])
            else:
                self.errors.add(cell, f"Other rows of this one are saved already, as record {record}. Open that, and use “Add a beetle”.")

    def _is(self, sample, cells):
        """Whether these say nothing about a beetle but what is said about this one already."""
        now = now_in(sample)
        different = {column: cell for column, cell in cells.items() if not agree(column, cell.text, now[column])}
        for column in (SPECIES, GIVEN):
            if column in different and now["taxonID"] and leads_to(different[column].text) == now["taxonID"]:
                del different[column]
        if not {SPECIES, GIVEN}.isdisjoint(different):
            return False
        said = self.judge.look(Update.BEETLE, sample, {column: day_alone(cell.text) if column in DAYS else cell.text for column, cell in different.items()})
        return not said.errors and not said.changes

    # What the forms say

    def look(self):
        """Let the forms look at what is new. First the vials: when it was collected counts for who identified the beetles."""
        blank = _blank()
        for vial in self.vials:
            cells = self.cells[Update.VIAL].get(vial.line, {})
            if vial.here:
                self._compare(vial.here, cells)
            else:
                self.look_at_vial(vial.line, blank, cells)
                self._look_at_gaps(Update.VIAL, vial.line, cells)
        blank = _blank()   # another one, because nothing may change in what a form has seen
        for vial in self.vials:
            blank.vial.event.eventDate = vial.here.event.eventDate if vial.here else self._new_value(Update.VIAL, vial.line, "eventDate")
            for row in vial.new:
                self.look_at_beetle(row.line, blank, row.of_beetle)
                self._look_at_gaps(Update.BEETLE, row.line, row.of_beetle)

    def _new_value(self, about, which, field):
        """What a field of something new will say."""
        return self.changes[about].get(which, {}).get(field, ("", ""))[1]

    def _compare(self, vial, cells):
        """What rows say about a vial that is here has to be the same. Else nobody knows which of the two is right."""
        sample = editing.new_in(vial)
        now = now_in(sample)
        boxes, of = self.boxes_of_vial(sample, {column: cell for column, cell in cells.items() if not agree(column, cell.text, now[column])})
        said = self.judge.look(Update.VIAL, sample, boxes)
        for box, (why, instead, was) in said.errors.items():
            self.errors.add(of.get(box) or next(iter(of.values()))._replace(column=box, text=was), why, instead)
        for field, (is_now, _) in said.changes.items():
            self.errors.add(of["public" if field == "public_from" else field], IS_HERE, now=shown.in_words(field, editing.readable(is_now)))

    def _look_at_gaps(self, about, which, cells):
        """What nearly everybody knows about something new, as in the form for one."""
        for field in NewVialForm.gaps:
            if table_of(field) == about and field not in cells and not (field == SPECIES and GIVEN in cells):
                sexes = with_a_sex(self._new_value(about, which, "sex")) if field == "individualCount" else 0
                self.questions.add(Cell(which, field, ""), "This is still empty.", [sexes] if sexes else [])

    # What can be said about more than one row

    def look_together(self):
        for vial in self.vials:
            number = "" if vial.number == NEXT else "pin" if vial.number is None else vial.number
            for row in vial.new:
                if row.line in self.same_as:
                    self.questions.add(Cell(row.line, VIAL, str(number)), f"Row {self.same_as[row.line]} says exactly the same.")
            self._look_at_species(vial)
        self._look_at_numbers()
        notice(self)

    def _name(self, row):
        """The Name of what a beetle is, or None."""
        return self.named.get(self._new_value(Update.BEETLE, row.line, "scientificName"))

    def _look_at_species(self, vial):
        """The same species twice in a vial is one sample, most of the time."""
        there = {said.taxon_id or letters(said.scientificName): "is in the vial already" for said in (sample.current for sample in vial.beetles) if said}
        for row in vial.new:
            if name := self._name(row):
                which = name.taxon_id or letters(name.name)
                if which in there and row.line not in self.same_as:
                    self.questions.add(row.of_beetle.get(GIVEN) or row.of_beetle[SPECIES], f"This species {there[which]}.")
                there.setdefault(which, "is in the vial twice")

    def _look_at_numbers(self):
        """The numbers that people gave to new vials, as in the form (VialForm.look_at_number)."""
        given = {vial.is_new_with: vial for vial in self.vials if vial.is_new_with}
        before = editing.highest() if given or self.shared else 0
        for called, cell in self.shared.items():
            if called.isdecimal() and max(before, self.load.report["rows"]) < int(called) <= MOST:   # too high to count the vials with
                self.questions.add(cell, f"It gets the next free number. For a new vial with number {called} itself, write only {called}.")
        order, images = sorted(given), {}
        for start in range(0, len(order), AT_ONCE):
            images |= links.species_of_vials(order[start:start + AT_ONCE], self.load.by)
        given_up = editing.given_up() if given else ()
        for number in order:
            ask, others = partial(self.questions.add, Cell(given[number].line, VIAL, str(number))), [image.taxon for image in images.get(number, ())]
            species = [name and name.taxon for name in map(self._name, given[number].new)]
            if number in given_up:
                ask("Another vial had this number before.")
            elif others and all(links.compare(taxon, species) == links.DIFFERENT for taxon in others):
                ask(f"Images of a vial with this number show {', '.join(taxon.scientific_name for taxon in others)}.")
            elif number > before + FAR:
                ask(f"The number before it is {before}.")
            before = max(before, number)

    def look_for_twins(self, made):
        """The same beetles from the same collecting event, {the line of a row: the sample that it made}. They may be here already, from somebody else."""
        about = {line: (sample.vial.event_id, sample.current.name_id, sample.individualCount, sample.sex)
                 for line, sample in made.items() if sample.current.name_id}
        there, events, first = {}, [*{event for event, *_ in about.values()}], min((sample.pk for sample in made.values()), default=0)
        for start in range(0, len(events), AT_ONCE):
            for *its, record, number in Identification.objects.filter(
                    is_current=True, sample__gone_since=None, sample__lt=first, sample__vial__event__in=events[start:start + AT_ONCE]).order_by("-sample").values_list(
                    "sample__vial__event", "name", "sample__individualCount", "sample__sex", "sample", "sample__vial__number"):
                there[tuple(its)] = f"vial {number}" if number else f"record {record}"
        for vial in self.vials:
            for row in vial.new if not vial.here else ():
                if (where := there.get(about.get(row.line))) and row.line not in self.same_as:
                    self.questions.add(row.of_beetle.get(GIVEN) or row.of_beetle[SPECIES], f"The same is in {where} already.")

    def look_for_corrections(self, made):
        """
        Who sees a mistake in a table that is saved can correct it in the file, and upload that once more. Then what is right would come next to what is
        wrong. So: (the table that these rows were in, as far as that can be seen, its samples that they are not like any more), or None.
        """
        if not made:
            return None
        records, tables = {*self.left_out.values()}, Load.objects.defer("content", "report").filter(kind=Load.Kind.NEW, state=Load.State.LOADED)
        came_with = {*Update.objects.filter(table=Update.BEETLE, kind=Update.Kind.ADDED, number__in=records).values_list("load", flat=True)}
        lately = [*tables.filter(state_since__gt=timezone.now() - LATELY).order_by("-pk")]
        of_this_name = [table for table in lately if bare_name(table.file_name) == bare_name(self.load.file_name)][:FEW]
        of_this_person = [table for table in lately if table.by_id == self.load.by_id and table not in of_this_name][:FEW]
        for table in (*tables.filter(pk__in=came_with - {None}), *of_this_name, *of_this_person):
            others = visible_samples(self.load.by).exclude(pk__in=records).filter(
                pk__in=table.updates.filter(table=Update.BEETLE, kind=Update.Kind.ADDED).values("number")).order_by("pk")
            if table.pk not in came_with:
                others = _like([*made.values()], [*read(with_everything(others))], nearly_all=table in of_this_person)
            if others:
                return table, [sample.pk for sample in others]
        return None

    # And then

    def to_add(self):
        """
        {the line of a row: (a sample that is not in the database yet, the changes to it, its key)}, for editing.add_many. In the order of the file:
        that is the order of the record numbers.
        """
        new = {}
        for vial in self.vials:
            its = vial.here or Vial(number=vial.number, event=Event(), **self.owner_of(vial))
            for row in vial.new:
                said = {} if vial.here or row is not vial.new[0] else self.changes[Update.VIAL].get(vial.line, {})
                new[row.line] = editing.new_in(its), said | self.changes[Update.BEETLE].get(row.line, {}), self.keys[row.line]
        return dict(sorted(new.items()))

    def owner_of(self, vial):
        """Who a new vial belongs to, as far as no row says that: what most vials say, of those that agree with what the rows say."""
        given = {field: cell.wanted for field, cell in self.cells[Update.VIAL].get(vial.line, {}).items() if field in OWNER}
        return {field: text for field, text in editing.usual_owner(given).items() if field not in given}

    @property
    def seen(self):
        """What somebody who looks at the check has seen: which rows are new, and which vials are here."""
        return fingerprint([row.line for vial in self.vials for row in vial.new], [vial.number for vial in self.vials if vial.here])


def _blank():
    """A sample of which nothing is known yet."""
    return editing.new_in(Vial(event=Event()))


def shared_by(text):
    """What a new vial that more than one row is about is called, without capitals: "1" for "new 1", "trap 3" for "new tube: trap 3". Or None."""
    found = SHARED.fullmatch(text)
    called = found and (found[1] or found[2])
    return called if called and A_LABEL.fullmatch(called) else None


def bare_name(file_name):
    """The name of a file without what says which copy of it that is: "catches" for "Catches (1).csv" and "catches_corrected.xlsx"."""
    name, there = re.sub(r"\.[a-z]{2,4}$", "", file_name.casefold()), None
    while name != there:
        name, there = A_COPY.sub("", name), name
    return name


def _like(new, others, nearly_all=False):
    """
    The ones of the others that are the same as one of these new samples but for a field or two, when that goes for at least half of the new ones,
    or for `nearly_all` of both.
    """
    def about(sample):
        """What is said about it, that is the same for many others."""
        said = {field: editing.readable(getattr(sample.vial.event if field in editing.OF_AN_EVENT else sample.vial, field))
                for field in editing.OF_ITS_VIAL if field != "public_from"}   # that says when it was saved
        its = sample.current or Identification()
        return (its.name_id, sample.individualCount, sample.sex), said | {field: getattr(its, field) for field in editing.WHO_AND_WHEN}

    there, found = defaultdict(list), []
    for sample in others:
        beetle, said = about(sample)
        there[beetle].append((sample, said))
    for sample in new:
        beetle, said = about(sample)
        same = next((one for one in there[beetle][:AMONG] if sum(said[field] != one[1][field] for field in said) <= NEARLY), None)
        if same:
            there[beetle].remove(same)
            found.append(same[0])
    enough = len(found) > A_FEW and len(found) >= NEARLY_ALL * max(len(new), len(others)) if nearly_all else len(found) * 2 >= len(new)
    return found if enough else []


# 3. Do it

def do(load):
    """
    Add what is new in the table, and say what happened. Unusable when there is anything wrong in it, with a report that says what.
    """
    if "rows" not in load.report:   # nobody has read the file yet
        rows, about = _rows_of(load)
        load.content, load.report = packed(rows), load.report | about
    locking.for_a_load()
    if not editing.entered_here():
        raise Unusable(CLOSED)
    with remembering():
        table = _New(load)
        table.take(json.loads(gzip.decompress(load.content)))
        table.look()
        table.look_together()
        report = load.report | {
            "errors": table.errors.as_report(), "look_at": table.questions.as_report(), "no_beetle": table.no_beetle, "questions": [],
            "left_out": {"count": len(table.left_out), "first": [*table.left_out.items()][:LISTED]}}
        if table.errors.found:
            raise Unusable("Please correct the table, and upload it again.", report)
        new, owners = table.to_add(), Counter("; ".join(dict.fromkeys(filter(None, table.owner_of(vial).values()))) for vial in table.vials if not vial.here)
    last_project, why = Project.objects.aggregate(last=Max("pk"))["last"] or 0, f"Table: {load.file_name}"
    new_places = storage.keep([changes["storageLocation"][1] for _, changes, _ in new.values() if "storageLocation" in changes], load.by, why)
    editing.add_many([*new.values()], load.by, table.named, load=load, why=why)
    made = {line: sample for line, (sample, _, _) in new.items()}
    table.look_for_twins(made)
    if corrected := table.look_for_corrections(made):
        before, records = corrected
        report["questions"].append({
            "key": "new", "choices": ["new"], "answer": load.answers.get("new"), "count": len(records), "where": [["record", pk] for pk in records[:FEW]],
            "table": {"pk": before.pk, "name": before.file_name, "when": before.state_since.isoformat()}})
    if load.state != Load.State.CHECKING and load.report["seen"] != table.seen:   # by now other rows are new, or other vials are here
        report["questions"].append({"key": "seen", "choices": ["yes"], "answer": None})
    is_undone = load.state == Load.State.CHECKING or bool(unanswered(report))   # all of this, after we have said what happened (loading.py)
    if is_undone and made:
        _give_back(min(sample.pk for sample in made.values()))
    del owners[""]
    [(owner, count)] = owners.most_common(1) or [("", 0)]
    return report | {
        "look_at": table.questions.as_report(), "seen": table.seen, "owner": {"says": owner, "count": count},
        "projects": [*Project.objects.filter(pk__gt=last_project).values_list("pk", flat=True)], "places": new_places,
        **_what_is_new(table, made, is_undone)}


def _give_back(first):
    """
    The database never gives a number twice, also when what got it is undone. So without this the next sample would get a higher record number each
    time that somebody has a table checked. Nobody else can add one before that is over (locking.py).
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT setval(pg_get_serial_sequence('lab_sample', 'id'), %s, false)", [first])


def _what_is_new(table, made, is_undone):
    """How much is new, and a line for each of the first samples. A check does not say which numbers they get: somebody else can be first."""
    vials, lines = [vial for vial in table.vials if vial.new], []
    of = {row.line: vial for vial in vials for row in vial.new}
    for line, sample in [*made.items()][:LISTED]:
        vial, event, said = of[line], sample.vial.event, sample.current
        lines.append({
            "row": line, "number": None if is_undone and vial.number == NEXT else sample.vial.number, "is_here": bool(vial.here), "is_pin": vial.number is None,
            "with": vial.new[0].line if vial.new[0].line != line and vial.number in (NEXT, None) else None, "record": None if is_undone else sample.pk,
            "species": said.taxon.scientific_name if said.taxon else said.scientificName, "is_known": bool(said.taxon), "beetles": shown.how_many(sample),
            "place": shown.place(event), "when": shown.day(event.eventDate), "who": event.recordedBy})
    new = [vial for vial in vials if not vial.here]
    given = [made[vial.new[0].line].vial.number for vial in new if vial.number == NEXT and not is_undone]
    return {"samples": len(made), "vials": sum(vial.number is not None for vial in new), "pins": sum(vial.number is None for vial in new), "numbers": shown.in_ranges(given),
            "into": len(vials) - len(new), "events": len({made[vial.new[0].line].vial.event_id for vial in new}),
            "public": sum(sample.vial.is_public for sample in made.values()), "new": lines}
