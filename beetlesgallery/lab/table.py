"""
What a search finds as a table for Excel: one row for each sample, with everything that is said about it (docs/samples.md). The
columns are called what the fields are called here, so most of them are terms of Darwin Core. A second sheet says what each of
them is.

Nothing is left out for being private: it is for people who may see all of that.
"""
from datetime import UTC

import xlsxwriter
from django.db import models
from django.utils import timezone
from xlsxwriter.utility import xl_range

from .darwin_core import DC, DWC, FROM_DUBLIN_CORE, OCCURRENCE, name_of
from .models import Event, Identification, Load, Sample, Vial
from .visible import read, with_everything

AT_ONCE = 500
LAST_ROW = 50_000   # that people can fill in: as many as sheets.py reads

# These have a column of their own (row_of), or say something only to this site
NOT_AS_IT_IS = {"id", "number", "vial", "event", "sample", "project", "public_from", "scientificName", "taxon", "name", "is_current",
                "first_day", "last_day"}
RENAMED = {"entered_by": "enteredBy", "entered_on": "enteredOn", "gone_since": "removedOn"}
FIELDS = {model: {field.name: RENAMED.get(field.name, field.name) for field in model._meta.concrete_fields if field.name not in NOT_AS_IT_IS}
          for model in (Identification, Sample, Event, Vial)}   # {table: {its field: the column}}
OF_THE_SPECIES = {"scientificName": "Species: the name in the gallery's list, or else the name as given",
                  "taxonID": "Species ID in the gallery's list", "subfamily": "Subfamily", "tribe": "Tribe", "genus": "Genus",
                  "specificEpithet": "Second part of the species name"}
COLUMNS = {"vialNumber": "Vial number", "catalogNumber": "Record number", **OF_THE_SPECIES, "nameAsGiven": "Name as given",
           **{column: str(model._meta.get_field(name).verbose_name) for model, fields in FIELDS.items() for name, column in fields.items()},
           "project": "Project", "public": "Public: yes, no, or from which day on", "link": "Its page in the gallery",
           "downloadedOn": "Downloaded on"}   # {the column: what it is}
TEXTS = {column for model, fields in FIELDS.items() for name, column in fields.items() if isinstance(model._meta.get_field(name), models.TextField)} - {
    "eventDate", "dateIdentified"}   # Excel turns "7 Jun 2017" into a day, and that is right only there


def moment():
    """
    Until when updates are in a table that is made now, for who edits it and uploads it again (tables.py). Ask this before anything else.
    What a load does that goes on now is not there yet, but will have been made since it began.
    """
    now = timezone.now()
    busy = Load.objects.filter(state=Load.State.LOADING, state_since__gt=now - Load.LONG).order_by("state_since").first()
    return min(now, busy.state_since) if busy else now


def row_of(sample, link=None, when=None):
    vial, said = sample.vial, sample.current or Identification()
    row = {column: getattr(thing, name) for thing in (said, sample, vial.event, vial) for name, column in FIELDS[type(thing)].items()}
    species = name_of(said)
    return row | {column: species.get(column) for column in OF_THE_SPECIES} | {
        "vialNumber": vial.number, "catalogNumber": sample.pk, "nameAsGiven": said.scientificName,
        "removedOn": sample.gone_since and timezone.localdate(sample.gone_since),
        "project": vial.project and vial.project.name,
        "public": "yes" if vial.is_public else f"from {vial.public_from}" if vial.public_from else "no", "link": link,
        "downloadedOn": when and f"{when.astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC"}   # it can be uploaded in another time zone


def in_order(samples, numbers):
    """The ones of these samples with these record numbers, in the order of the numbers and a few at a time."""
    for start in range(0, len(numbers), AT_ONCE):
        some = numbers[start:start + AT_ONCE]
        here = {sample.pk: sample for sample in read(with_everything(samples.filter(pk__in=some)))}
        yield from (here[number] for number in some)


def write_table(out, samples, link_of, when):
    """Write the table into the file `out`. `link_of(sample)` is the address of its page, and `when` the moment() of it."""
    book = xlsxwriter.Workbook(out, {"constant_memory": True})
    sheet, heading = _first_sheet(book, 2)
    sheet.set_column(0, len(COLUMNS) - 1, 16)
    _write_row(sheet, 0, COLUMNS, heading)
    count = 0
    for count, sample in enumerate(samples, 1):
        row = row_of(sample, link_of(sample), when)
        _write_row(sheet, count, (row[column] for column in COLUMNS))
    sheet.autofilter(0, 0, count, len(COLUMNS) - 1)
    sheet.ignore_errors({"number_stored_as_text": xl_range(0, 0, count, len(COLUMNS) - 1)})   # no green corner on a field number
    _explain(book, heading, {column: (what,) for column, what in COLUMNS.items()}, "What it is")
    book.close()


def write_empty(out, columns):
    """
    Write a table for people to fill in: {a column: (what it is, what to write)}. Excel says that beside each cell that they go to. Where a text
    belongs it leaves what they type alone: "1-2" is no day there.
    """
    book = xlsxwriter.Workbook(out)
    sheet, heading = _first_sheet(book, 1)
    text = book.add_format({"num_format": "@"})
    for number, (column, about) in enumerate(columns.items()):
        sheet.set_column(number, number, 18, text if column in TEXTS else None)
        sheet.data_validation(1, number, LAST_ROW, number, {"validate": "any", "input_message": "\n".join(filter(None, about))})
    _write_row(sheet, 0, columns, heading)
    sheet.ignore_errors({"number_stored_as_text": xl_range(0, 0, LAST_ROW, len(columns) - 1)})
    _explain(book, heading, columns, "What it is", "What to write")
    book.close()


def _first_sheet(book, stays):
    """The sheet for the samples, of which the headings and the first columns stay in sight; and how a heading looks."""
    sheet = book.add_worksheet("Samples")
    sheet.freeze_panes(1, stays)
    return sheet, book.add_format({"bold": True})


def _explain(book, heading, columns, *titles):
    """The second sheet: {a column: what there is to say about it}, under these titles, and its term of Darwin Core."""
    sheet = book.add_worksheet("Columns")
    sheet.set_column(0, len(titles), 32)
    sheet.set_column(len(titles) + 1, len(titles) + 1, 60)
    _write_row(sheet, 0, ("Column", *titles, "Term of Darwin Core"), heading)
    for number, (column, about) in enumerate(columns.items(), 1):
        term = f"{DC if column in FROM_DUBLIN_CORE else DWC}{column}" if column in OCCURRENCE else ""
        _write_row(sheet, number, (column, *about, term))


def _write_row(sheet, line, values, form=None):
    """Numbers as numbers, and all the rest as a text, also when it looks like a formula. (Excel takes 32,767 letters of it.)"""
    for column, value in enumerate(values):
        if isinstance(value, (int, float)):
            sheet.write_number(line, column, value, form)
        elif value:
            said = str(value)
            if said.startswith("<r>"):   # xlsxwriter would take it for its own and write it into the file as it is
                said = f" {said}"
            sheet.write_string(line, column, said, form)
