"""
The cells of a table about samples that somebody uploads (docs/samples.md, "Many samples at once"): which field a column is about, when two texts
say the same, and what the forms make of them (judging.py). For edits (tables.py) and for new samples (adding.py).
"""
import re
from collections import defaultdict
from functools import lru_cache
from typing import NamedTuple

from . import editing, links, names, shown, written
from .at_the_lab import FIELDS, SAME, letters, tidy
from .judging import Judge
from .loading import Unusable
from .models import Event, Update, Vial
from .sheets import UNSEEN
from .table import COLUMNS, row_of

CLEAR = "CLEAR"   # only like this: the weather can be clear
AT_ONCE = 500
LISTED = 300   # different things that a report names. It always says how many there are
FEW = 5        # rows or vials, of what is the same for many

RECORD, VIAL, WHEN = "catalogNumber", "vialNumber", "downloadedOn"
GENUS, EPITHET = "genus", "specificEpithet"
ONLY_TO_READ = {"taxonID", "subfamily", "tribe", GENUS, EPITHET, "enteredBy", "enteredOn", "removedOn", "storagePlace"}
NO_EDIT = {RECORD, WHEN, "link"}   # they say which sample it is
HALVES = ("decimalLatitude", "decimalLongitude")   # a place on Earth is one thing everywhere else
SPECIES, GIVEN = "scientificName", "nameAsGiven"   # what the gallery calls it, and what somebody said that it is
DAYS = {"eventDate", "dateIdentified", "enteredOn", "removedOn"}
# The field that a column is about, when that has another name (editing.TABLE_OF)
FIELD = {**dict.fromkeys(HALVES, "coordinates"), GIVEN: "scientificName", "public": "public_from", VIAL: "number"}
LABELS = COLUMNS | {SPECIES: "Species", "coordinates": "Coordinates", "public": "Public", "storagePlace": "Where it is"}
AN_ERROR = re.compile(r"#(?:N/A|REF!|VALUE!|NAME\?|DIV/0!|NUM!|NULL!|SPILL!|CALC!)")
DITTO = re.compile(r"""["”“„〃]|''|’’|,,|(?:ditto|dito|idem|same|(?:the )?same as above|as above|see above)\.?""", re.IGNORECASE)
NOT_A_VALUE = "This is an error of Excel. Write the value, or leave the cell empty."
THE_SAME = "Write it out in every row."
A_NUMBER = re.compile(r"-?\d+(?:[.,]\d+)?")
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


def column_called(heading):
    """Our column for a heading, or None for one that we do not know."""
    return CALLED.get(_bare(heading))


class Cell(NamedTuple):
    """What a row says about one field. Its line is None when the table was never a file (tables.for_all)."""
    line: int
    column: str
    text: str
    record: int = None   # of a sample that is here, when it is about one

    @property
    def wanted(self):
        """What the field should say then."""
        return "" if self.text == CLEAR else self.text


# What is in the file

def is_of_the_lab(headings):
    """Whether these are the columns of the table with samples of the lab's own site, as its database has it."""
    return {"editedbyuser", "datelastmodified"} <= {*map(_bare, headings)}


def columns_of(headings):
    """Our column for each heading; None for one that we do not know."""
    columns, there = [*map(column_called, headings)], {}
    for column, heading in zip(columns, headings):
        its = "coordinates" if column in HALVES and "coordinates" in columns else column
        if column and its in there:
            raise Unusable(f"The columns “{there[its]}” and “{heading.strip()}” are about the same. Keep one of them.")
        there[its] = heading.strip()
    return columns


def texts_of(line, texts, headings, columns, not_known):
    """{a column: the text} of one row. What is in a column that we do not know is counted in `not_known`, by its heading."""
    cells = {}
    for number, text in enumerate(map(str.strip, texts)):
        heading, column = (headings[number].strip(), columns[number]) if number < len(headings) else ("", None)
        if column:
            cells[column] = text
        elif text and not heading:
            raise Unusable(f"Row {line}: “{text[:50]}” is in a column without a heading. In a .csv file, a text with a comma in it has to be between quotation marks.")
        elif text:
            not_known[heading] += 1
    return cells


# What a cell says

def table_of(column):
    """Whether it is said about a beetle, or about the vial that it is in."""
    return Update.VIAL if editing.TABLE_OF.get(FIELD.get(column, column)) in (Event, Vial) else Update.BEETLE


def no_value(text):
    """Why this cannot be what a cell says, or None."""
    return NOT_A_VALUE if AN_ERROR.fullmatch(text) else THE_SAME if DITTO.fullmatch(text) else None


def a_number(text, kind):
    """
    12 for "12" and "UFFE 12", or for "Vial 12". None when it is no such number. Some programs write 12.0 for each number of a column that has
    empty cells.
    """
    if alone := re.fullmatch(r"([0-9]{1,9})(?:\.0?)?", text):
        return int(alone[1])
    said = links.read(text)
    return said[1] if said and said[0] == (links.RECORD if kind == RECORD else links.VIAL) else None


def now_in(sample):
    """What the download says about it now, {a column: the value}."""
    return row_of(sample) | {"coordinates": shown.coordinates(sample.vial.event.coordinates)}


def says_the_same(column, text, now):
    """
    Whether a cell says what is here now, for a table that went through Excel: 007 became 7 there, 2017-06-14 became 6/14/2017 and a
    number of twelve digits 1.23457E+11. Of a very long text it keeps the start.
    """
    said, there = _plain("" if text == CLEAR else text), format(now, ".15g") if isinstance(now, float) else _plain(now)
    if said == there or len(said) > 32_000 and there.startswith(said):
        return True
    if column == VIAL:
        return there.isdigit() and a_number(said, VIAL) == int(there)
    if column in DAYS:
        return bool(there) and there in shown.days_meant(day_alone(said))
    if column == "public":
        (when, day), (is_now, its) = public_in(said), public_in(there)
        return when == is_now and (day == its or its in shown.days_meant(day))
    if column == "coordinates":
        return bool(there) and shown.read_coordinates(said) == shown.read_coordinates(there)
    if re.fullmatch(r"\d\.\d+E\+\d\d", said) and there.isdigit():
        return format(float(there), f".{len(said) - 6}E") == said
    return bool(A_NUMBER.fullmatch(said) and A_NUMBER.fullmatch(there)) and as_float(said) == as_float(there)


@lru_cache(maxsize=50_000)   # most of a table is the same in many rows
def meaning(column, text):
    """
    What a cell says, as something that is the same for all ways to write it: "6/14/2017" and "14 Jun 2017", "USA" and "United States". It only
    depends on the text, and not on what is here by now.
    """
    said = _plain("" if text == CLEAR else text)
    if column == "public":
        when, day = public_in(said)
        return when, *(shown.days_meant(day) or [day])
    if column in DAYS and (days := shown.days_meant(day_alone(said))):
        return tuple(days)
    if column == "country" or column in written.PEOPLE:
        return written.meaning(column, said)
    return as_float(said) if A_NUMBER.fullmatch(said) else letters(said)


def agree(column, text, now):
    """The same as says_the_same, but also for two texts that only mean the same."""
    return says_the_same(column, text, now) or meaning(column, text) == meaning(column, "" if now is None else str(now))


def _plain(value):
    return tidy(None if value is None else str(value).translate(UNSEEN), False)


def as_float(text):
    return float(text.replace(",", "."))


def day_alone(text):
    """Without the time that Excel writes behind a day."""
    return re.sub(r"[ T]0?0:00(:00)?$", "", text)


def public_in(text):
    """What a cell says about that: "yes", "no", or "later" with the day that is in it."""
    said = text.casefold()
    return (PUBLIC[said], "") if said in PUBLIC else ("later", said.removeprefix("public ").removeprefix("from "))


def leads_to(written):
    """The species ID that this name is, or None."""
    return names.typed_here(written).taxon_id if written else None


# What there is to say about it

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


class Table:
    """
    What the rows of a table do, before anything is saved. The forms look at it here. For Update.VIAL and Update.BEETLE each:

    cells: {which one: {a column: its Cell}}
    changes: {which one: {a field: (what it is now, what it should be)}}
    """

    def __init__(self, load):
        headings = load.report.get("headings", {})
        self.load, self.columns, self.judge = load, {*headings}, Judge()
        self.cells, self.changes = {table: defaultdict(dict) for table in Update.HERE}, {table: {} for table in Update.HERE}
        self.named = {}   # {a name that somebody gives: its Name}
        self.errors, self.questions = Remarks(headings), Remarks(headings)

    def take_cell(self, which, cell):
        """This cell says something about a vial or a beetle. More than one row can say it about the same one, but not something else."""
        table = table_of(cell.column)
        before = self.cells[table][which].setdefault(cell.column, cell)
        if not (agree(cell.column, cell.text, before.wanted) or says_the_same(cell.column, before.text, cell.wanted)):
            self.errors.add(cell, f"Row {before.line} says something else about the same {'vial' if table == Update.VIAL else 'record'}: “{before.text[:100]}”.")

    def look_at_vial(self, which, sample, cells):
        """What these cells, {a column: its Cell}, change about the vial of this sample. It is in `changes` then, under `which`."""
        boxes, of = self.boxes_of_vial(sample, cells)
        self._keep(Update.VIAL, which, self.judge.look(Update.VIAL, sample, boxes), of, sample)

    def boxes_of_vial(self, sample, cells):
        """
        ({a box of the form: what is in it}, {the box: the cell that it comes from}). One that cannot be filled in is an error, and is left out: the
        form can still look at the others.
        """
        boxes = {column: day_alone(cell.wanted) if column in DAYS else cell.wanted for column, cell in cells.items() if column not in (*HALVES, "public")}
        of = {box: cells[box] for box in boxes}
        if "public" in cells:
            when, day = public_in(cells["public"].wanted)
            if when == "later" and not shown.days_meant(day):
                self.errors.add(cells["public"], "Write yes, no, or from which day on: “from 14 Jun 2030”.")
            else:
                of["public"] = of["public_day"] = cells["public"]
                boxes["public"], boxes["public_day"] = when, day
        if halves := [cells[half] for half in HALVES if half in cells]:
            now = now_in(sample)
            north, east = (_with_a_point(cells[half].wanted if half in cells else str(now[half] or "")) for half in HALVES)
            if bool(north) != bool(east):
                self.errors.add(halves[0], f"The {'latitude' if east else 'longitude'} is missing. The two belong together.")
            else:
                of["coordinates"], boxes["coordinates"] = halves[0], ", ".join(filter(None, (north, east)))
        return boxes, of

    def look_at_beetle(self, which, sample, cells):
        """The same for what is said about the beetle itself."""
        boxes = {column: day_alone(cell.wanted) if column in DAYS else cell.wanted for column, cell in cells.items() if column not in (SPECIES, GIVEN)}
        of = {box: cells[box] for box in boxes}
        if its := self._name_in(cells):
            of["scientificName"], boxes["scientificName"] = its, its.wanted
        said = self.judge.look(Update.BEETLE, sample, boxes)
        self._keep(Update.BEETLE, which, said, of, sample)
        if said.name:
            self.named[said.changes["scientificName"][1]] = said.name

    def _name_in(self, cells):
        """
        The cell with what the beetle is, or None. A table has both what the gallery calls it and what somebody said that it is, and the
        first follows from the second.
        """
        species, given = cells.get(SPECIES), cells.get(GIVEN)
        if not (species and given):
            return species or given
        if letters(given.wanted).startswith(letters(species.wanted)) and species.wanted or leads_to(given.wanted) == leads_to(species.wanted) is not None:
            return given
        self.errors.add(species, f"The name as given is another one: “{given.text}”. Change one of the two, and the other one follows.")
        return None

    def _keep(self, table, which, said, of, sample):
        """What the forms said, each at its cell. It can also be about what is there already, next to what is new."""
        first = next(iter(of.values()), None)
        for box, (why, instead, was) in said.errors.items():
            self.errors.add(of.get(box) or first._replace(column=box, text=was), why, instead)
        for box, (why, instead, was) in said.questions.items():
            about = sample.vial.event_id if box in editing.OF_AN_EVENT else which
            self.questions.add(of.get(box) or first._replace(column=box, text=was), why, instead, now=was, about=about)
        if said.changes:
            self.changes[table][which] = said.changes


def _with_a_point(text):
    return text.replace(",", ".") if A_NUMBER.fullmatch(text) else text
