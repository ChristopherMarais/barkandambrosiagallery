"""
Many samples at once (docs/samples.md): a table that somebody uploads on Data, or one new value for all samples that a search finds.

Each row of a table is about one sample, by its record number, and each column is a field. "Download" in Browse gives such a table, and people
edit it in Excel. Only what is different in it from what is here is an edit:

  - A cell that still says what is here changes nothing, also when Excel has turned it round. Nor does an empty one: CLEAR empties a field.
  - What somebody else has updated here since the table was downloaded stays as it is now.
  - What is said about a vial or its collecting event goes for all beetles in it, so one row is enough to change it.

The forms look at it as if somebody had typed it there (judging.py). What is an error in one cell stops the whole table. What is a question in
a form is only told here.

A table takes the same steps as a copy of the lab's database, and do() is the work for two of them (loading.py). Each update that it makes is
in the history of the sample, with the table that it came from. undo() turns those round.
"""
import gzip
import json
import re
from collections import Counter, defaultdict
from datetime import UTC, datetime
from functools import lru_cache
from itertools import islice
from typing import NamedTuple

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from beetlesgallery.beetles_app.templatetags.beetle_tags import digit_groups_text

from . import editing, files, locking, sheets, shown, storage
from .at_the_lab import RECORDS, WORDS, letters, tidy
from .cells import (
    AT_ONCE, AT_THE_LAB, CLEAR, FEW, FIELD, GIVEN, HALVES, LABELS, LISTED, NO_EDIT, ONLY_TO_READ, RECORD, SPECIES, VIAL, WHEN,
    Cell, Remarks, Table, a_number, column_called, columns_of, is_of_the_lab, leads_to, no_value, now_in, says_the_same, table_of, texts_of)
from .loading import Unusable
from .models import Event, Load, Name, Sample, Update, Vial
from .noticing import notice
from .remembering import remembering
from .table import COLUMNS
from .visible import read, visible_samples, with_everything
from .written import AGAIN, written_before

TO_EDIT, TO_READ = ({column: what for column, what in COLUMNS.items() if (column in ONLY_TO_READ | NO_EDIT | {VIAL}) == is_it} for is_it in (False, True))
NOT_A_FIELD = {editing.AGAIN, "name"}   # in an update: which identification, and which Name

LABS = defaultdict(list)   # {our column: the lab's columns that it is made from}
for _labs, _ours in AT_THE_LAB.items():
    LABS[_ours].append(_labs)
for _ours, _more in {"eventDate": ["eventDate", "latestDateCollected"], "recordedBy": ["recordedBy", "recordedByID"], "identifiedBy": ["identifiedBy", "identificationByID"],
                     "dateIdentified": ["dateIdentified"], SPECIES: ["scientificName", "taxonID"], GIVEN: ["scientificName", "taxonID"],
                     "public": ["uffeDaysUntilPublic", "dateEntered"]}.items():
    LABS[_ours] += _more

NO_NUMBERS = ("There is no column with record numbers. Start from a table that you download in Browse, or call a column “catalogNumber” (or “vialNumber”, "
              "for what is said about vials).")
NEW_ONES = " For new samples there is “Add many samples”."   # from the switch day on (editing.py)
THE_LABS_OWN = "This is a table of the lab's own site. To bring the samples here up to date with that, upload its whole database (.sql or .sqlite)."
OVER = "This is a table of the lab's own site. Samples are entered here now, so what is there is not used any more."


# 1. What is in the file

def receive(name, data, by):
    """Keep a file with a table, and put the check in the queue."""
    return wait(Load.Kind.TABLE, name, data, {}, by)


def for_all(samples, column, text, by, asked=""):
    """The same for one new value for all of these samples. `asked` is the address of the list that has them (browse.py)."""
    now = timezone.now().isoformat()
    rows = [[None, now, {RECORD: str(pk), column: text}] for pk in samples.order_by("pk").values_list("pk", flat=True)]
    about = {"rows": len(rows), "for_all": {"column": column, "text": text, "asked": asked}}
    return wait(Load.Kind.TABLE, f"{LABELS[column]}: {'empty' if text == CLEAR else text}", packed(rows), about, by)


def wait(kind, name, content, about, by):
    """A table of this kind that is checked next."""
    with transaction.atomic():
        waiting = (Load.State.CHECKING, Load.State.CHECKED)
        for pk in Load.objects.filter(kind=kind, by=by, state__in=waiting).values_list("pk", flat=True):
            Load.move(pk, waiting, Load.State.DISCARDED)   # one of each kind waits for each person
        about = about | {"whose": by.pk, "zone": timezone.get_current_timezone_name()}
        load = Load.objects.create(kind=kind, file_name=name[:255], by=by, content=content, report=about)
    from .tasks import check_load_task
    transaction.on_commit(lambda: check_load_task.delay(load.pk))
    return load


def packed(rows):
    return gzip.compress(json.dumps(rows).encode(), 6)


def _are_headings(line):
    return not {RECORD, VIAL}.isdisjoint(map(column_called, line))


def _what_is_different(load):
    """
    (The rows with something in them that is not here, what the report says about all others): [its line, when the table was downloaded, {a
    column: the text}]. This can take a while, and people go on updating samples. So do() looks at these rows again.
    """
    start, kept, notes = timezone.now(), [], {}
    about = {"not_known": Counter(), "read_only": Counter(), "rows": 0, "hidden": 0, "empty": 0, "as_of": None}
    try:
        headings, rows = sheets.read(*files.opened(bytes(load.content)), _are_headings, notes)
        columns = _columns_of(headings)
        while some := [_as_row(line, texts, headings, columns, about) for line, texts in islice(rows, AT_ONCE)]:
            about["rows"] += len(some)
            about["hidden"] += sum(line in notes["hidden"] for line, *_ in some)
            for (line, when, cells), (samples, _) in zip(some, _about_these(some, load.by)):
                about["as_of"] = min(filter(None, (about["as_of"], when)), default=None)
                if samples:
                    now, which = now_in(samples[0]), RECORD if RECORD in cells else VIAL
                    about["empty"] += sum(not text and now.get(column) not in (None, "") for column, text in cells.items() if column not in ONLY_TO_READ)
                    different = _different(cells, samples)
                    about["read_only"].update(column for column in different if column in ONLY_TO_READ)
                    different = {column: text for column, text in different.items() if column not in ONLY_TO_READ}
                    if not different and WHEN not in cells:
                        continue
                    cells = {column: cells[column] for column in (which, WHEN) if column in cells} | different
                kept.append([line, (when or start).isoformat(), cells])
    except (files.Unknown, sheets.Unreadable) as problem:
        raise Unusable(str(problem)) from problem
    return kept, about | {
        "headings": {column: heading.strip() for column, heading in zip(columns, headings) if column}, "as_of": about["as_of"] and about["as_of"].isoformat(),
        "not_known": [*about["not_known"]], "read_only": [[LABELS[column], count] for column, count in about["read_only"].most_common()],
        "sheets": notes["sheets"], "letters": notes["letters"]}


def _columns_of(headings):
    if headings is None:
        raise Unusable(NO_NUMBERS + (NEW_ONES if editing.entered_here() else ""))
    if is_of_the_lab(headings):
        raise Unusable(OVER if editing.entered_here() else THE_LABS_OWN)
    return columns_of(headings)


def _as_row(line, texts, headings, columns, about):
    """(Its line, when the table was downloaded, {a column: the text})"""
    cells = texts_of(line, texts, headings, columns, about["not_known"])
    said = cells.pop(WHEN, "")
    when = _moment(said, timezone.get_current_timezone())
    if said and not when:
        cells[WHEN] = said   # take() says that it is wrong
    return line, when, cells


@lru_cache(maxsize=100)   # it is the same in each row
def _moment(text, zone):
    """When a table was downloaded, also when somebody wrote that in their own way: "12/28/2026 2:03 PM". None when it does not say so."""
    found = re.fullmatch(r"(.{6,20}?)[ t](\d\d?)[:.](\d\d)(?:[:.](\d\d))?(?: ?([ap])m)?( ?utc|z)?", text.casefold())
    days = [day for day in shown.days_meant(found[1]) if len(day) == 10] if found else []
    if not days:
        return None
    hour = int(found[2]) % 12 + (12 if found[5] == "p" else 0) if found[5] else int(found[2])
    try:
        when = parse_datetime(f"{min(days)} {hour:02}:{found[3]}:{found[4] or '00'}")   # of two days it can be the first
        return timezone.make_aware(when, UTC if found[6] else zone)
    except ValueError:   # 25 o'clock
        return None


# What a row is about, and what is different in it

def _about_these(rows, by):
    """For each of these rows: (the samples that it is about, what is wrong). That is the one with its record number, or else all in its vial."""
    new_ones = NEW_ONES if editing.entered_here() else ""
    asked = [(kind, a_number(cells.get(kind, ""), kind)) for _, _, cells in rows for kind in [RECORD if RECORD in cells else VIAL]]
    here, there = visible_samples(by, removed=True), defaultdict(list)
    for sample in read(with_everything(here.filter(pk__in=[number for kind, number in asked if kind == RECORD and number]))):
        there[RECORD, sample.pk].append(sample)
    in_vials = [number for kind, number in asked if kind == VIAL and number]
    for sample in read(with_everything(here.filter(gone_since=None, vial__number__in=in_vials).order_by("pk"))) if in_vials else ():
        there[VIAL, sample.vial.number].append(sample)
    for (kind, number), (_, _, cells) in zip(asked, rows):
        text, what = cells.get(kind, ""), "record" if kind == RECORD else "vial"
        yield there[kind, number], (
            f"There is no {what} with this number." if number else f"This is not the number of a {what}." if text else f"This row has no {what} number.{new_ones}")


def _different(cells, samples):
    """The cells that say something else about one of these samples than what is here: {a column: the text}."""
    now, different = [now_in(sample) for sample in samples], {}
    for column, text in cells.items():
        if text and column not in NO_EDIT:
            is_about = now if table_of(column) == Update.BEETLE else now[:1]
            if not all(text == str(one[column]) or says_the_same(column, text, one[column]) for one in is_about):
                different[column] = text
    return different


# What was updated since the table was downloaded

class Before(NamedTuple):
    """An update of what a cell is about, since the table was downloaded."""
    is_older: bool   # the cell says what was there before it, so nobody has edited the cell
    by: int          # the id of the account, or None when it came from the lab
    who: str


class _Since:
    """All that was updated in these samples since this moment. Not by a table that is undone: people correct it, and upload it again."""

    def __init__(self, moment, samples):
        self.records = defaultdict(list)   # {a vial: the records in it}: the lab says everything about a vial in each of them
        for record, vial in Sample.objects.filter(vial__in={sample.vial_id for sample in samples}).values_list("pk", "vial_id"):
            self.records[vial].append(record)
        self.updates = defaultdict(list)
        about = {Update.BEETLE: [sample.pk for sample in samples], Update.VIAL: self.records.keys(), RECORDS: [one for some in self.records.values() for one in some]}
        for update in Update.objects.filter(made_at__gte=moment).exclude(load__state=Load.State.UNDONE).filter(
                Q(*(Q(table=table, number__in=[*numbers]) for table, numbers in about.items()), _connector=Q.OR)).order_by("pk"):
            self.updates[update.table, update.number].append(update)
        named = {sample.current.name_id for sample in samples if sample.current}
        self.names = Name.objects.filter(decided_at__gte=moment).in_bulk(named)

    def of(self, sample, cell, when):
        """What happened to what this cell is about: [Before]."""
        fields = {SPECIES: (SPECIES, "taxon"), VIAL: ("number", "vial")}.get(cell.column, (FIELD.get(cell.column, cell.column),))
        for update in (*self.updates[Update.BEETLE, sample.pk], *self.updates[Update.VIAL, sample.vial_id]):
            its = [field for field in fields if field in update.values]
            if its and update.made_at >= when:
                yield Before(any(_was(cell, field, update.values[field][0]) for field in its), update.by_id, _who(update.by_name, update.made_at))
        for update in (one for record in self.records[sample.vial_id] for one in self.updates[RECORDS, record]):
            its = [labs for labs in LABS[cell.column] if labs in update.values]
            if its and update.made_at >= when and (table_of(cell.column) == Update.VIAL or update.number == sample.pk):
                yield Before(any(_was_at_the_lab(cell, labs, update.values[labs][0]) for labs in its), None, f"the lab, {_day(update.made_at)}")
        name = self.names.get(sample.current.name_id) if sample.current and cell.column == SPECIES else None
        if name and name.decided_at >= when:
            entries = {name.sure, *name.history.values_list("taxon", flat=True)} - {None}
            yield Before(leads_to(cell.wanted) in entries or letters(cell.text) == letters(sample.current.scientificName), name.decided_by_id,
                         _who(name.decided_by_name, name.decided_at))


def _was(cell, field, value):
    """Whether the cell says this, that an update has kept (editing.readable)."""
    if field == "taxon":
        return bool(value) and value.endswith(f" [{leads_to(cell.wanted)}]")
    if cell.column == "public":
        value = "no" if value is None else "yes" if value == "always" or value <= timezone.now().date().isoformat() else f"from {value}"   # like Vial.is_public
    elif cell.column in HALVES:
        value = value and value.split(", ")[HALVES.index(cell.column)]
    elif field == "vial":
        value = value.removeprefix("Vial ")
    return says_the_same(cell.column, cell.text, value) or cell.column == SPECIES and letters(cell.text) == letters(value)


def _was_at_the_lab(cell, labs, value):
    """The same for a value of the lab. There a project, for example, is written in many ways."""
    if labs == "uffeIsPublic":
        value = "yes" if value == 1 else "no"
    value = tidy(value, labs in WORDS)
    return says_the_same(cell.column, cell.text, value) or letters(cell.wanted) == letters(value)


def _who(name, when):
    return f"{name or 'somebody'}, {_day(when)}"


def _day(when):
    return shown.day(timezone.localdate(when).isoformat())


# 2. What to say about it

class _Table(Table):
    """What the rows change: which one that is about is the id of a vial, or a record."""

    def __init__(self, load):
        super().__init__(load)
        headings = load.report.get("headings", {})
        self.whose = load.report["whose"]   # who made the table. Somebody else can save it
        self.again = {}   # {a record: what somebody else says that it is}
        self.corrected = 0   # names, of beetles that nobody has looked at again
        self.lost = {}    # {the line of a row about nothing that is here: what it says}
        self.stays, self.older = Remarks(headings), Remarks(headings)

    def take(self, rows):
        """Go through the rows: what is different, and is still about what the person saw."""
        for start in range(0, len(rows), AT_ONCE):
            some = [(line, datetime.fromisoformat(when), cells) for line, when, cells in rows[start:start + AT_ONCE]]
            about = [*_about_these(some, self.load.by)]
            since = _Since(min(when for _, when, _ in some), [sample for samples, _ in about for sample in samples])
            for (line, when, cells), (samples, wrong) in zip(some, about):
                if WHEN in cells:   # else what others did since would be gone without a word
                    self.errors.add(Cell(line, WHEN, cells[WHEN]), "This is not a day with a time. Write it like 2026-12-28 14:05.")
                if not samples:
                    which = RECORD if RECORD in cells else VIAL
                    self.errors.add(Cell(line, which, cells.get(which, "")), wrong)
                    self.lost[line] = cells
                for column, text in _different(cells, samples).items() if samples else ():
                    self._take(Cell(line, column, text, samples[0].pk), samples, since, when)

    def _take(self, cell, samples, since, when):
        sample, table = samples[0], table_of(cell.column)
        if cell.column == SPECIES and all(one.current and one.current.taxon_id and one.current.taxon_id == leads_to(cell.wanted) for one in samples):
            return   # another way to write the same species
        updates = [*since.of(sample, cell, when)]
        if older := next((one for one in updates if one.is_older), None):
            self.older.add(cell, older.who, text="")
        elif theirs := next((one for one in reversed(updates) if one.by != self.whose), None):
            self.stays.add(cell, f"updated by {theirs.who}", now=str(now_in(sample)[cell.column] or ""))
        elif sample.gone_since:
            self.stays.add(cell, "This record was removed. Put it back first.")
        elif why := no_value(cell.text):
            self.errors.add(cell, why)
        elif cell.column == VIAL:
            now = f"in vial {sample.vial.number}" if sample.vial.number else "not in a vial"
            self.errors.add(cell, f"This record is {now}. To move it, open it and use “Move”.")
        elif table == Update.BEETLE and len(samples) > 1:
            self.errors.add(cell, f"There are {len(samples)} kinds of beetle in vial {sample.vial.number}. A column “{RECORD}” says which one is meant.")
        else:
            if cell.text.upper() == CLEAR != cell.text:
                self.questions.add(cell, f"This is saved as a word. To empty the field, write {CLEAR}.")
            self.take_cell(sample.vial_id if table == Update.VIAL else sample.pk, cell)

    def look(self):
        """Let the forms look at it. First the vials: when it was collected counts for who identified the beetles."""
        for table, look in ((Update.VIAL, self.look_at_vial), (Update.BEETLE, self._look_at_beetle)):
            which = [*self.cells[table].items()]
            for start in range(0, len(which), AT_ONCE):
                some = {pk: (next(iter(cells.values())).record, cells) for pk, cells in which[start:start + AT_ONCE]}
                records = visible_samples(self.load.by).filter(pk__in=[record for record, _ in some.values()])
                samples = {sample.pk: sample for sample in read(with_everything(records))}
                for pk, (record, cells) in some.items():
                    look(pk, samples[record], cells)
        self._look_at_the_lost()

    def _look_at_the_lost(self):
        """
        What else is wrong in a row about nothing that is here, whatever it should be about: people want to know that at once too. Half of a place is
        no mistake there, and nor are two names: what goes with them can be here.
        """
        blank = editing.new_in(Vial(event=Event()))
        for line, said in self.lost.items():
            cells = {column: Cell(line, column, text) for column, text in said.items() if text and column not in {VIAL, SPECIES, *NO_EDIT, *ONLY_TO_READ}
                     and (column not in HALVES or all(map(said.get, HALVES)))}
            for cell in [*cells.values()]:
                if why := no_value(cell.text):
                    self.errors.add(cells.pop(cell.column), why)
            for table, look in ((Update.VIAL, self.look_at_vial), (Update.BEETLE, self.look_at_beetle)):
                look(("row", line), blank, {column: cell for column, cell in cells.items() if table_of(column) == table})

    def _look_at_beetle(self, pk, sample, cells):
        if when := self.changes[Update.VIAL].get(sample.vial_id, {}).get("eventDate"):
            sample.vial.event.eventDate = when[1]   # it is not saved from here
        before = sample.current
        self.look_at_beetle(pk, sample, cells)
        changes = self.changes[Update.BEETLE].get(pk, {})
        name = self.named.get(changes["scientificName"][1]) if "scientificName" in changes else None
        if not (name and before and before.scientificName) or _is_the_same(before, name):
            return
        if changes.keys().isdisjoint(editing.WHO_AND_WHEN):
            self.corrected += 1
            return
        # Somebody looked at the beetle again. The label on it is still the same. All else is only said about this name when it is in the table
        now = {field: changes.get(field, (None, getattr(before, field)))[1] for field in editing.OF_AN_IDENTIFICATION if field != "taxon"}
        for field in now.keys() - {"scientificName", "verbatimIdentification", "typeStatus"} - self.columns - changes.keys():
            now[field] = ""
        its = cells.get(GIVEN) or cells[SPECIES]
        if not now["identifiedBy"]:
            self.errors.add(its, "Write who says so, in “identifiedBy”.")
        elif "dateIdentified" not in changes and now["dateIdentified"]:
            self.questions.add(its._replace(column="dateIdentified"), "This is still the day of the identification before.", text=shown.day(now["dateIdentified"]))
        self.again[pk] = now
        self.changes[Update.BEETLE][pk] = {field: change for field, change in changes.items() if field not in now}


def _is_the_same(said, name):
    """Whether this name is the species that a beetle is said to be, written another way."""
    return name.taxon_id == said.taxon_id if name.taxon_id and said.taxon_id else letters(name.name) == letters(said.scientificName)


# 3. Do it

ALL, THESE = "all", "these"   # the answers to the question about other vials


def do(load):
    """
    Put what is different in the table into the samples, and say what happened. Unusable when there is anything wrong in it, with a report
    that says what.
    """
    if "rows" not in load.report:   # nobody has read the file yet
        with remembering():   # where each vial is, is only there to read
            rows, about = _what_is_different(load)
        load.content, load.report = packed(rows), load.report | about
    locking.for_a_load()
    with remembering():
        table = _Table(load)
        table.take(json.loads(gzip.decompress(load.content)))
        table.look()
        notice(table)
    report = load.report | {
        "errors": table.errors.as_report(), "stays": table.stays.as_report(), "older": table.older.as_report(),
        "look_at": _worth_a_look(table.questions), "corrected": table.corrected, "questions": []}
    if table.errors.found:
        raise Unusable("Please write it another way." if "for_all" in report else "Please correct the table, and upload it again.", report)
    if others := _others_of_their_events(table.changes[Update.VIAL]):
        report["questions"] = [{"key": "others", "choices": [ALL, THESE], "answer": load.answers.get("others"), "count": len(others),
                                "where": [*places_of(others[:FEW]).values()]}]
    about = {"load": load, "why": f"Edit all, for {digit_groups_text(report['rows'])} samples" if "for_all" in report else f"Table: {load.file_name}"}
    report["places"] = storage.keep([its["storageLocation"][1] for its in table.changes[Update.VIAL].values() if "storageLocation" in its], load.by, about["why"])
    editing.save_vials(table.changes[Update.VIAL], load.by, only_these=load.answers.get("others") != ALL, **about)
    editing.save_beetles({pk: changes for pk, changes in table.changes[Update.BEETLE].items() if changes}, load.by, table.named, **about)
    editing.identify_many(table.again, load.by, table.named, **about)
    return report | _what_happened(load)


def _worth_a_look(questions):
    """
    Without those that only say how it was so far. Who writes "Old Mill" for each "Old Mil" that there is, or another country for all that
    is from there, corrects that. But when most of the others still say it, it can be a mistake.
    """
    for key, one in [*questions.found.items()]:
        column, now = key[0], one["now"]
        is_how_it_was = one["instead"] == [now] or one["text"] == now and not one["instead"]
        if is_how_it_was and (field := FIELD.get(column, column)) in AGAIN and len(questions.about[key]) * 2 >= written_before(field).get(now, 0):
            del questions.found[key]
    return questions.as_report()


def _others_of_their_events(changes):
    """
    The ids of the vials that the table does not change, but that are from the same collecting events as those that it does. Not when it says
    different things about one event: then that was more than one, and the others stay.
    """
    about = {pk: said for pk, its in changes.items() if (said := frozenset((field, change) for field, change in its.items() if field in editing.OF_AN_EVENT))}
    ways = defaultdict(set)
    for vial, event in Vial.objects.filter(pk__in=about).values_list("pk", "event_id"):
        ways[event].add(about[vial])
    return [*Vial.objects.filter(event__in=[event for event, said in ways.items() if len(said) == 1]).exclude(pk__in=about).order_by("pk").values_list("pk", flat=True)]


def places_of(vials):
    """{the id of a vial: ["vial", its number] or ["record", its first record]}: where to find it."""
    found = {}
    for vial, number, record in Sample.objects.filter(vial__in=vials).order_by("pk").values_list("vial", "vial__number", "pk"):
        found.setdefault(vial, ["vial", number] if number else ["record", record])
    return found


def _what_happened(load):
    """What was updated with this table: how much, and [a field in words, what it was, what it became] with how many times that was, and where."""
    updates = [*Update.objects.filter(load=load).order_by("pk").values_list("table", "number", "values")]
    vials, beetles = ({number for table, number, _ in updates if table == wanted} for wanted in Update.HERE)
    places, today, public = places_of(vials), timezone.now().date().isoformat(), set()
    fields, found = Counter(), {}
    for table, number, values in updates:
        for field, (was, became) in values.items():
            if field in NOT_A_FIELD or field == SPECIES and shown.is_only_the_species(values):
                continue
            fields[field] += 1
            one = found.setdefault((field, was, became), {
                "field": shown.OURS[field], "was": shown.in_words(field, was), "became": shown.in_words(field, became), "count": 0, "where": []})
            one["count"] += 1
            if len(one["where"]) < FEW:
                one["where"].append(places.get(number) if table == Update.VIAL else ["record", number])
            if field == "public_from" and _is_public(became, today) and not _is_public(was, today):
                public.add(number)
    order = [*shown.OURS]
    here = Sample.objects.filter(gone_since=None)
    return {"changes": {"different": len(found), "first": [one for _, one in sorted(
                found.items(), key=lambda one: (order.index(one[0][0]), -one[1]["count"]))][:LISTED]},
            "fields": [[shown.OURS[field], count] for field, count in fields.most_common()],
            "vials": len(vials), "beetles": len(beetles), "samples": here.filter(Q(vial__in=vials) | Q(pk__in=beetles)).count(),
            "again": sum(editing.AGAIN in values for _, _, values in updates), "public": here.filter(vial__in=public).count()}


def _is_public(value, today):
    """Of a day the way an update keeps it."""
    return value is not None and (value == "always" or value <= today)
