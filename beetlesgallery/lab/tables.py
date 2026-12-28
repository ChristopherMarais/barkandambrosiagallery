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

from beetlesgallery.beetles_app.player_names import shown_name
from beetlesgallery.beetles_app.templatetags.beetle_tags import digit_groups_text

from . import editing, files, links, locking, names, sheets, shown
from .at_the_lab import FIELDS, RECORDS, SAME, WORDS, letters, tidy
from .judging import Judge
from .loading import Unusable
from .models import Event, Load, Name, Sample, Update, Vial
from .remembering import remembering
from .table import COLUMNS, row_of
from .visible import read, visible_samples, with_everything
from .written import AGAIN, written_before

CLEAR = "CLEAR"
AT_ONCE = 500
LISTED = 300   # different things that a report names. It always says how many there are
FEW = 5        # rows or vials, of what is the same for many

RECORD, VIAL, WHEN = "catalogNumber", "vialNumber", "downloadedOn"
ONLY_TO_READ = {"taxonID", "subfamily", "tribe", "genus", "specificEpithet", "enteredBy", "enteredOn", "removedOn"}
NO_EDIT = {RECORD, WHEN, "link"}   # they say which sample it is
HALVES = ("decimalLatitude", "decimalLongitude")   # a place on Earth is one thing everywhere else
SPECIES, GIVEN = "scientificName", "nameAsGiven"   # what the gallery calls it, and what somebody said that it is
DAYS = {"eventDate", "dateIdentified", "enteredOn", "removedOn"}
# The field that a column is about, when that has another name (editing.TABLE_OF)
FIELD = {**dict.fromkeys(HALVES, "coordinates"), GIVEN: "scientificName", "public": "public_from", VIAL: "number"}
LABELS = COLUMNS | {SPECIES: "Species", "coordinates": "Coordinates"}
AN_ERROR = re.compile(r"#(?:N/A|REF!|VALUE!|NAME\?|DIV/0!|NUM!|NULL!|SPILL!|CALC!)")
A_NUMBER = re.compile(r"-?\d+(?:[.,]\d+)?")
NOT_A_FIELD = {editing.AGAIN, "name"}   # in an update: which identification, and which Name
PUBLIC = {**dict.fromkeys(("no", "n", "false", "0", ""), "no"), **dict.fromkeys(("yes", "y", "true", "1"), "yes")}

# What the lab's own site calls them, and what people do
AT_THE_LAB = {labs: ours for ours, labs in SAME.items() if ours in COLUMNS} | {
    "uffeID": RECORD, "uffeVialID": VIAL, "uffeProject": "project", "uffeIsPublic": "public", "recordEnteredBy": "enteredBy", "dateEntered": "enteredOn"}
ALSO = {"uffe": RECORD, "record": RECORD, "vial": VIAL, "species": SPECIES, "coordinates": "coordinates"}


def _bare(heading):
    """"Vial number", "vialNumber" and "vial_number" are the same column."""
    return re.sub(r"[\W_]", "", heading).casefold()


CALLED = {_bare(name): column for name, column in (
    *ALSO.items(), *((FIELDS[labs], ours) for labs, ours in AT_THE_LAB.items()), *AT_THE_LAB.items(),
    *((label, column) for column, label in COLUMNS.items()), *((column, column) for column in COLUMNS))}   # the last one counts
LABS = defaultdict(list)   # {our column: the lab's columns that it is made from}
for _labs, _ours in AT_THE_LAB.items():
    LABS[_ours].append(_labs)
for _ours, _more in {"eventDate": ["eventDate", "latestDateCollected"], "recordedBy": ["recordedBy", "recordedByID"], "identifiedBy": ["identifiedBy", "identificationByID"],
                     "dateIdentified": ["dateIdentified"], SPECIES: ["scientificName", "taxonID"], GIVEN: ["scientificName", "taxonID"],
                     "public": ["uffeDaysUntilPublic", "dateEntered"]}.items():
    LABS[_ours] += _more

NO_NUMBERS = ("There is no column with record numbers. Start from a table that you download in Browse, or call a column “catalogNumber” (or “vialNumber”, "
              "for what is said about vials).")
THE_LABS_OWN = "This is a table of the lab's own site. To bring the samples here up to date with that, upload its whole database (.sql or .sqlite)."


class Cell(NamedTuple):
    """What a row says about one field. Its line is None when the table was never a file (for_all)."""
    line: int
    column: str
    text: str
    record: int   # of a sample that it is about, or None

    @property
    def wanted(self):
        """What the field should say then."""
        return "" if self.text.upper() == CLEAR else self.text


# 1. What is in the file

def receive(name, data, by):
    """Keep a file with a table, and put the check in the queue."""
    return _wait(name, data, {}, by)


def for_all(samples, column, text, by, asked=""):
    """The same for one new value for all of these samples. `asked` is the address of the list that has them (browse.py)."""
    now = timezone.now().isoformat()
    rows = [[None, now, {RECORD: str(pk), column: text}] for pk in samples.order_by("pk").values_list("pk", flat=True)]
    about = {"rows": len(rows), "for_all": {"column": column, "text": text, "asked": asked}}
    return _wait(f"{LABELS[column]}: {'empty' if text == CLEAR else text}", _packed(rows), about, by)


def _wait(name, content, about, by):
    with transaction.atomic():
        waiting = (Load.State.CHECKING, Load.State.CHECKED)
        for pk in Load.objects.filter(kind=Load.Kind.TABLE, by=by, state__in=waiting).values_list("pk", flat=True):
            Load.move(pk, waiting, Load.State.DISCARDED)   # one of each person waits at a time
        about = about | {"whose": by.pk, "zone": timezone.get_current_timezone_name()}
        load = Load.objects.create(kind=Load.Kind.TABLE, file_name=name[:255], by=by, content=content, report=about)
    from .tasks import check_load_task
    transaction.on_commit(lambda: check_load_task.delay(load.pk))
    return load


def _packed(rows):
    return gzip.compress(json.dumps(rows).encode(), 6)


def _are_headings(line):
    return not {RECORD, VIAL}.isdisjoint(CALLED.get(_bare(text)) for text in line)


def _what_is_different(load):
    """
    (The rows with something in them that is not here, what the report says about all others): [its line, when the table was downloaded, {a
    column: the text}]. This can take a while, and people go on updating samples. So do() looks at these rows again.
    """
    start, kept, about = timezone.now(), [], {"not_known": Counter(), "read_only": Counter(), "rows": 0, "empty": 0, "as_of": None}
    by_vial = defaultdict(list)   # {a vial: [(a line about it, the columns in which that is different)]}
    try:
        headings, rows = sheets.read(*files.opened(bytes(load.content)), _are_headings)
        columns = _columns_of(headings)
        while some := [_as_row(line, texts, headings, columns, about) for line, texts in islice(rows, AT_ONCE)]:
            about["rows"] += len(some)
            for (line, when, cells), (samples, _) in zip(some, _about_these(some, load.by)):
                about["as_of"] = min(filter(None, (about["as_of"], when)), default=None)
                if samples:
                    now, which = _now(samples[0]), RECORD if RECORD in cells else VIAL
                    about["empty"] += sum(not text and now.get(column) not in (None, "") for column, text in cells.items() if column not in ONLY_TO_READ)
                    different = _different(cells, samples)
                    about["read_only"].update(column for column in different if column in ONLY_TO_READ)
                    different = {column: text for column, text in different.items() if column not in ONLY_TO_READ}
                    by_vial[samples[0].vial_id].append((line, {column for column in different if _table_of(column) == Update.VIAL}))
                    if not different:
                        continue
                    cells = {which: cells[which]} | different
                kept.append([line, (when or start).isoformat(), cells])
    except (files.Unknown, sheets.Unreadable) as problem:
        raise Unusable(str(problem)) from problem
    return kept, about | {
        "headings": {column: heading.strip() for column, heading in zip(columns, headings) if column}, "as_of": about["as_of"] and about["as_of"].isoformat(),
        "not_known": [*about["not_known"]], "read_only": [[LABELS[column], count] for column, count in about["read_only"].most_common()],
        "partly": [*_partly(by_vial)][:LISTED]}


def _columns_of(headings):
    """Our column for each heading; None for one that we do not know."""
    if headings is None:
        raise Unusable(NO_NUMBERS)
    if {"editedbyuser", "datelastmodified"} <= {*map(_bare, headings)}:
        raise Unusable(THE_LABS_OWN)
    columns, there = [CALLED.get(_bare(heading)) for heading in headings], {}
    for column, heading in zip(columns, headings):
        its = "coordinates" if column in HALVES and "coordinates" in columns else column
        if column and its in there:
            raise Unusable(f"The columns “{there[its]}” and “{heading.strip()}” are about the same. Keep one of them.")
        there[its] = heading.strip()
    return columns


def _as_row(line, texts, headings, columns, about):
    """(Its line, when the table was downloaded, {a column: the text})"""
    cells = {}
    for number, text in enumerate(map(str.strip, texts)):
        heading, column = (headings[number].strip(), columns[number]) if number < len(headings) else ("", None)
        if column:
            cells[column] = text
        elif text and not heading:
            raise Unusable(f"Row {line}: “{text[:50]}” is in a column without a heading. In a .csv file, a text with a comma in it has to be between quotation marks.")
        elif text:
            about["not_known"][heading] += 1
    if (said := cells.pop(WHEN, "")) and not (when := _moment(said, timezone.get_current_timezone())):
        raise Unusable(f"Row {line}: “{said[:50]}” in the column “{WHEN}” is not a day with a time. Write it like 2026-12-28 14:05.")
    return line, when if said else None, cells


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


def _partly(by_vial):
    """What only some of the rows about a vial have changed: [a column, in how many vials, a line that did, a line that did not]."""
    found = defaultdict(list)
    for rows in by_vial.values():
        for column in sorted(set().union(*(columns for _, columns in rows))):
            did, did_not = ([line for line, columns in rows if (column in columns) == is_it] for is_it in (True, False))
            if did_not:
                found[column].append((did[0], did_not[0]))
    for column, lines in sorted(found.items(), key=lambda one: -len(one[1])):
        yield [LABELS[column], len(lines), *lines[0]]


# What a row is about, and what is different in it

def _about_these(rows, by):
    """For each of these rows: (the samples that it is about, what is wrong). That is the one with its record number, or else all in its vial."""
    asked = [(kind, _a_number(cells.get(kind, ""), kind)) for _, _, cells in rows for kind in [RECORD if RECORD in cells else VIAL]]
    here, there = visible_samples(by, removed=True), defaultdict(list)
    for sample in read(with_everything(here.filter(pk__in=[number for kind, number in asked if kind == RECORD and number]))):
        there[RECORD, sample.pk].append(sample)
    in_vials = [number for kind, number in asked if kind == VIAL and number]
    for sample in read(with_everything(here.filter(gone_since=None, vial__number__in=in_vials).order_by("pk"))) if in_vials else ():
        there[VIAL, sample.vial.number].append(sample)
    for (kind, number), (_, _, cells) in zip(asked, rows):
        text, what = cells.get(kind, ""), "record" if kind == RECORD else "vial"
        yield there[kind, number], (
            f"There is no {what} with this number." if number else f"This is not the number of a {what}." if text else f"This row has no {what} number.")


def _a_number(text, kind):
    """12 for "12" and "UFFE 12", or for "Vial 12". None when it is no such number."""
    said = links.read(text)
    return int(text) if re.fullmatch("[0-9]{1,9}", text) else said[1] if said and said[0] == (links.RECORD if kind == RECORD else links.VIAL) else None


def _now(sample):
    """What the download says about it now, {a column: the value}."""
    return row_of(sample) | {"coordinates": shown.coordinates(sample.vial.event.coordinates)}


def _different(cells, samples):
    """The cells that say something else about one of these samples than what is here: {a column: the text}."""
    now, different = [_now(sample) for sample in samples], {}
    for column, text in cells.items():
        if text and column not in NO_EDIT:
            is_about = now if _table_of(column) == Update.BEETLE else now[:1]
            if not all(text == str(one[column]) or _says_the_same(column, text, one[column]) for one in is_about):
                different[column] = text
    return different


def _says_the_same(column, text, now):
    """
    Whether a cell says what is here now, for a table that went through Excel: 007 became 7 there, 2017-06-14 became 6/14/2017 and a
    number of twelve digits 1.23457E+11. Of a very long text it keeps the start.
    """
    said, there = _plain("" if text.upper() == CLEAR else text), format(now, ".15g") if isinstance(now, float) else _plain(now)
    if said == there or len(said) > 32_000 and there.startswith(said):
        return True
    if column == VIAL:
        return there.isdigit() and _a_number(said, VIAL) == int(there)
    if column in DAYS:
        return bool(there) and there in shown.days_meant(_day_alone(said))
    if column == "public":
        (when, day), (is_now, its) = _public(said), _public(there)
        return when == is_now and (day == its or its in shown.days_meant(day))
    if column == "coordinates":
        return bool(there) and shown.read_coordinates(said) == shown.read_coordinates(there)
    if re.fullmatch(r"\d\.\d+E\+\d\d", said) and there.isdigit():
        return format(float(there), f".{len(said) - 6}E") == said
    return bool(A_NUMBER.fullmatch(said) and A_NUMBER.fullmatch(there)) and _as_float(said) == _as_float(there)


def _plain(value):
    return tidy(value, False)


def _as_float(text):
    return float(text.replace(",", "."))


def _day_alone(text):
    """Without the time that Excel writes behind a day."""
    return re.sub(r"[ T]0?0:00(:00)?$", "", text)


def _public(text):
    """What a cell says about that: "yes", "no", or "later" with the day that is in it."""
    said = text.casefold()
    return (PUBLIC[said], "") if said in PUBLIC else ("later", said.removeprefix("public ").removeprefix("from "))


def _table_of(column):
    """Whether it is said about a beetle, or about the vial that it is in."""
    return Update.VIAL if editing.TABLE_OF.get(FIELD.get(column, column)) in (Event, Vial) else Update.BEETLE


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
                Q(*(Q(table=table, number__in=[*numbers]) for table, numbers in about.items()), _connector=Q.OR)).select_related("by").order_by("pk"):
            self.updates[update.table, update.number].append(update)
        named = {sample.current.name_id for sample in samples if sample.current}
        self.names = Name.objects.filter(decided_at__gte=moment).select_related("decided_by").in_bulk(named)

    def of(self, sample, cell, when):
        """What happened to what this cell is about: [Before]."""
        fields = {SPECIES: (SPECIES, "taxon"), VIAL: ("number", "vial")}.get(cell.column, (FIELD.get(cell.column, cell.column),))
        for update in (*self.updates[Update.BEETLE, sample.pk], *self.updates[Update.VIAL, sample.vial_id]):
            its = [field for field in fields if field in update.values]
            if its and update.made_at >= when:
                yield Before(any(_was(cell, field, update.values[field][0]) for field in its), update.by_id, _who(update.by, update.made_at))
        for update in (one for record in self.records[sample.vial_id] for one in self.updates[RECORDS, record]):
            its = [labs for labs in LABS[cell.column] if labs in update.values]
            if its and update.made_at >= when and (_table_of(cell.column) == Update.VIAL or update.number == sample.pk):
                yield Before(any(_was_at_the_lab(cell, labs, update.values[labs][0]) for labs in its), None, f"the lab, {_day(update.made_at)}")
        name = self.names.get(sample.current.name_id) if sample.current and cell.column == SPECIES else None
        if name and name.decided_at >= when:
            entries = {name.sure, *name.history.values_list("taxon", flat=True)} - {None}
            yield Before(_leads_to(cell.wanted) in entries or letters(cell.text) == letters(sample.current.scientificName), name.decided_by_id,
                         _who(name.decided_by, name.decided_at))


def _was(cell, field, value):
    """Whether the cell says this, that an update has kept (editing.readable)."""
    if field == "taxon":
        return bool(value) and value.endswith(f" [{_leads_to(cell.wanted)}]")
    if cell.column == "public":
        value = "no" if value is None else "yes" if value == "always" or value <= timezone.localdate().isoformat() else f"from {value}"
    elif cell.column in HALVES:
        value = value and value.split(", ")[HALVES.index(cell.column)]
    elif field == "vial":
        value = value.removeprefix("Vial ")
    return _says_the_same(cell.column, cell.text, value) or cell.column == SPECIES and letters(cell.text) == letters(value)


def _was_at_the_lab(cell, labs, value):
    """The same for a value of the lab. There a project, for example, is written in many ways."""
    if labs == "uffeIsPublic":
        value = "yes" if value == 1 else "no"
    value = tidy(value, labs in WORDS)
    return _says_the_same(cell.column, cell.text, value) or letters(cell.wanted) == letters(value)


def _leads_to(written):
    """The species ID that this name is, or None."""
    return names.typed_here(written).taxon_id if written else None


def _who(user, when):
    return f"{shown_name(user.username) if user else 'somebody'}, {_day(when)}"


def _day(when):
    return shown.day(timezone.localdate(when).isoformat())


# 2. What to say about it

class Remarks:
    """What there is to say about cells: the same is said once, with how many times and for which rows."""

    def __init__(self, headings):
        self.headings, self.found, self.about = headings, {}, defaultdict(set)

    def add(self, cell, why, instead=(), text=None, now="", about=None):
        """`now` is what it says here, when that matters. `about` is which event, vial or beetle that is, to count them."""
        text = cell.text if text is None else text
        key = cell.column, text, why, now, *instead
        one = self.found.setdefault(key, {
            "column": self.called(cell.column), "text": text, "why": why, "now": now, "instead": [*instead], "count": 0, "where": []})
        one["count"] += 1
        self.about[key].add(about)
        if len(one["where"]) < FEW:
            one["where"].append(["row", cell.line] if cell.line else ["record", cell.record])

    def called(self, column):
        """What people call it, and its heading in their file when that is something else."""
        heading, label = self.headings.get(column, ""), LABELS[column]
        return label if _bare(heading) in ("", _bare(label)) else f"{label} ({heading})"

    def as_report(self):
        return {"count": sum(one["count"] for one in self.found.values()), "different": len(self.found), "first": [*self.found.values()][:LISTED]}


class _Table:
    """What the rows of a table do, before anything is saved."""

    def __init__(self, load):
        self.load, self.judge, headings = load, Judge(), load.report.get("headings", {})
        self.whose = load.report["whose"]   # who made the table. Somebody else can save it
        self.columns = {*headings}
        self.cells = {table: defaultdict(dict) for table in Update.HERE}   # {the id of a vial, or a record: {a column: its Cell}}
        self.changes = {table: {} for table in Update.HERE}   # {the same: {a field: (what it is now, what it should be)}}
        self.again, self.named = {}, {}   # {a record: what somebody else says that it is}, {a name that somebody gives: its Name}
        self.corrected = 0   # names, of beetles that nobody has looked at again
        self.errors, self.questions, self.stays, self.older = (Remarks(headings) for _ in range(4))

    def take(self, rows):
        """Go through the rows: what is different, and is still about what the person saw."""
        for start in range(0, len(rows), AT_ONCE):
            some = [(line, datetime.fromisoformat(when), cells) for line, when, cells in rows[start:start + AT_ONCE]]
            about = [*_about_these(some, self.load.by)]
            since = _Since(min(when for _, when, _ in some), [sample for samples, _ in about for sample in samples])
            for (line, when, cells), (samples, wrong) in zip(some, about):
                if not samples:
                    which = RECORD if RECORD in cells else VIAL
                    self.errors.add(Cell(line, which, cells.get(which, ""), None), wrong)
                for column, text in _different(cells, samples).items() if samples else ():
                    self._take(Cell(line, column, text, samples[0].pk), samples, since, when)

    def _take(self, cell, samples, since, when):
        sample, table = samples[0], _table_of(cell.column)
        if cell.column == SPECIES and all(one.current and one.current.taxon_id and one.current.taxon_id == _leads_to(cell.wanted) for one in samples):
            return   # another way to write the same species
        updates = [*since.of(sample, cell, when)]
        if older := next((one for one in updates if one.is_older), None):
            self.older.add(cell, older.who, text="")
        elif theirs := next((one for one in reversed(updates) if one.by != self.whose), None):
            self.stays.add(cell, theirs.who, now=str(_now(sample)[cell.column] or ""))
        elif sample.gone_since:
            self.stays.add(cell, "This record was removed. Put it back first.")
        elif AN_ERROR.fullmatch(cell.text):
            self.errors.add(cell, "This is an error of Excel. Write the value, or leave the cell empty.")
        elif cell.column == VIAL:
            now = f"in vial {sample.vial.number}" if sample.vial.number else "not in a vial"
            self.errors.add(cell, f"This record is {now}. To move it, open it and use “Move”.")
        elif table == Update.BEETLE and len(samples) > 1:
            self.errors.add(cell, f"There are {len(samples)} kinds of beetle in vial {sample.vial.number}. A column “{RECORD}” says which one is meant.")
        else:
            which = sample.vial_id if table == Update.VIAL else sample.pk
            before = self.cells[table][which].setdefault(cell.column, cell)
            if not (_says_the_same(cell.column, cell.text, before.wanted) or _says_the_same(cell.column, before.text, cell.wanted)):
                self.errors.add(cell, f"Row {before.line} says something else about the same {'vial' if table == Update.VIAL else 'record'}: “{before.text[:100]}”.")

    def look(self):
        """Let the forms look at it. First the vials: when it was collected counts for who identified the beetles."""
        for table, look in ((Update.VIAL, self._look_at_vial), (Update.BEETLE, self._look_at_beetle)):
            which = [*self.cells[table].items()]
            for start in range(0, len(which), AT_ONCE):
                some = {pk: (next(iter(cells.values())).record, cells) for pk, cells in which[start:start + AT_ONCE]}
                records = visible_samples(self.load.by).filter(pk__in=[record for record, _ in some.values()])
                samples = {sample.pk: sample for sample in read(with_everything(records))}
                for pk, (record, cells) in some.items():
                    look(pk, samples[record], cells)

    def _look_at_vial(self, pk, sample, cells):
        boxes = {column: _day_alone(cell.wanted) if column in DAYS else cell.wanted for column, cell in cells.items() if column not in (*HALVES, "public")}
        of = {box: cells[box] for box in boxes}   # {a box of the form: the cell that it comes from}
        if "public" in cells:
            of["public"] = of["public_day"] = cells["public"]
            boxes["public"], boxes["public_day"] = when, day = _public(cells["public"].wanted)
            if when == "later" and not shown.days_meant(day):
                self.errors.add(cells["public"], "Write yes, no, or from which day on: “from 14 Jun 2030”.")
                return
        if halves := [cells[half] for half in HALVES if half in cells]:
            now = _now(sample)
            north, east = (_with_a_point(cells[half].wanted if half in cells else str(now[half] or "")) for half in HALVES)
            if bool(north) != bool(east):
                self.errors.add(halves[0], f"The {'latitude' if east else 'longitude'} is missing. The two belong together.")
                return
            of["coordinates"], boxes["coordinates"] = halves[0], ", ".join(filter(None, (north, east)))
        self._keep(Update.VIAL, pk, self.judge.look(Update.VIAL, sample, boxes), of, sample)

    def _look_at_beetle(self, pk, sample, cells):
        boxes = {column: _day_alone(cell.wanted) if column in DAYS else cell.wanted for column, cell in cells.items() if column not in (SPECIES, GIVEN)}
        of = {box: cells[box] for box in boxes}
        if its := self._name_in(cells):
            of["scientificName"], boxes["scientificName"] = its, its.wanted
        if when := self.changes[Update.VIAL].get(sample.vial_id, {}).get("eventDate"):
            sample.vial.event.eventDate = when[1]   # it is not saved from here
        said, before = self.judge.look(Update.BEETLE, sample, boxes), sample.current
        self._keep(Update.BEETLE, pk, said, of, sample)
        changes = self.changes[Update.BEETLE].get(pk, {})
        if "scientificName" not in changes:
            return
        if said.name:
            self.named[changes["scientificName"][1]] = said.name
        if not (said.name and before and before.scientificName) or _is_the_same(before, said.name):
            return
        if changes.keys().isdisjoint(editing.WHO_AND_WHEN):
            self.corrected += 1
            return
        # Somebody looked at the beetle again. The label on it is still the same. All else is only said about this name when it is in the table
        now = {field: changes.get(field, (None, getattr(before, field)))[1] for field in editing.OF_AN_IDENTIFICATION if field != "taxon"}
        for field in now.keys() - {"scientificName", "verbatimIdentification", "typeStatus"} - self.columns - changes.keys():
            now[field] = ""
        if not now["identifiedBy"]:
            self.errors.add(its, "Write who says so, in “identifiedBy”.")
        elif "dateIdentified" not in changes and now["dateIdentified"]:
            self.questions.add(its._replace(column="dateIdentified"), "This is still the day of the identification before.", text=shown.day(now["dateIdentified"]))
        self.again[pk] = now
        self.changes[Update.BEETLE][pk] = {field: change for field, change in changes.items() if field not in now}

    def _name_in(self, cells):
        """
        The cell with what the beetle is, or None. A table has both what the gallery calls it and what somebody said that it is, and the
        first follows from the second.
        """
        species, given = cells.get(SPECIES), cells.get(GIVEN)
        if not (species and given):
            return species or given
        if letters(given.wanted).startswith(letters(species.wanted)) and species.wanted or _leads_to(given.wanted) == _leads_to(species.wanted) is not None:
            return given
        self.errors.add(species, f"The name as given is another one: “{given.text}”. Change one of the two, and the other one follows.")
        return None

    def _keep(self, table, pk, said, of, sample):
        """What the forms said, each at its cell. It can also be about what is there already, next to what is new."""
        first = next(iter(of.values()), None)
        for box, (why, instead, was) in said.errors.items():
            self.errors.add(of.get(box) or first._replace(column=box, text=was), why, instead)
        for box, (why, instead, was) in said.questions.items():
            about = sample.vial.event_id if box in editing.OF_AN_EVENT else pk
            self.questions.add(of.get(box) or first._replace(column=box, text=was), why, instead, now=was, about=about)
        if said.changes:
            self.changes[table][pk] = said.changes


def _with_a_point(text):
    return text.replace(",", ".") if A_NUMBER.fullmatch(text) else text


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
        rows, about = _what_is_different(load)
        load.content, load.report = _packed(rows), load.report | about
    locking.for_a_load()
    with remembering():
        table = _Table(load)
        table.take(json.loads(gzip.decompress(load.content)))
        table.look()
    report = load.report | {
        "errors": table.errors.as_report(), "stays": table.stays.as_report(), "older": table.older.as_report(),
        "look_at": _worth_a_look(table.questions), "corrected": table.corrected, "questions": []}
    if table.errors.found:
        raise Unusable("Please write it another way." if "for_all" in report else "Please correct the table, and upload it again.", report)
    if others := _others_of_their_events(table.changes[Update.VIAL]):
        report["questions"] = [{"key": "others", "choices": [ALL, THESE], "answer": load.answers.get("others"), "count": len(others),
                                "where": [*places_of(others[:FEW]).values()]}]
    about = {"load": load, "why": f"Edit all, for {digit_groups_text(report['rows'])} samples" if "for_all" in report else f"Table: {load.file_name}"}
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
            if field in NOT_A_FIELD:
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
