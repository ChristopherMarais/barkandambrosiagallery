"""
What a search finds as a table for Excel: one row for each sample, with everything that is said about it (docs/samples.md). The
columns are called what the fields are called here, so most of them are terms of Darwin Core. A second sheet says what each of
them is.

Nothing is left out for being private: it is for people who may see all of that.

Such a table can have very many cells. So the database gives the values as they are, without an object for each sample, and the lines with the
samples are written here the way they stand in the file. All the rest of the file is made by xlsxwriter.
"""
import io
import re
from datetime import UTC
from functools import cache, lru_cache, partial, reduce
from urllib.parse import urljoin
from zipfile import ZIP_DEFLATED, ZipFile

import xlsxwriter
from django.db import models
from django.utils import timezone
from xlsxwriter.utility import xl_col_to_name, xl_range

from beetlesgallery.beetles_app.models import Taxon

from .darwin_core import DC, DWC, FROM_DUBLIN_CORE, OCCURRENCE, name_of
from .links import RECORD, VIAL, page
from .models import Event, Identification, Load, Sample, Vial
from .storage import places

LAST_ROW = 50_000   # that people can fill in: as many as sheets.py reads
LONGEST = 32_767    # letters that Excel takes in a cell

# These have a column of their own (_row), or say something only to this site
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
           "storagePlace": "Where it is: the place in “storageLocation”, or the one with its vial number", "project": "Project",
           "public": "Public: yes, no, or from which day on", "link": "Its page in the gallery",
           "downloadedOn": "Downloaded on"}   # {the column: what it is}
TEXTS = {column for model, fields in FIELDS.items() for name, column in fields.items() if isinstance(model._meta.get_field(name), models.TextField)} - {
    "eventDate", "dateIdentified"}   # Excel turns "7 Jun 2017" into a day, and that is right only there
MADE_FROM = {"vialNumber": "vial__number", "catalogNumber": "pk", "nameAsGiven": "current__scientificName",
             **{column: before + name for model, before in ((Identification, "current__"), (Sample, ""), (Event, "vial__event__"), (Vial, "vial__"))
                for name, column in FIELDS[model].items()},
             "project": "vial__project__name", "public": "vial__public_from"}   # {the column: where its value is, seen from a sample}
IN_OUR_LIST = ("valid_species_id", "subfamily", "tribe", "subtribe", "genus", "species", "subspecies", "scientific_name_authority")   # for name_of
ASKED = (*MADE_FROM.values(), *(f"current__taxon__{name}" for name in IN_OUR_LIST))
NOT_IN_THE_FILE = re.compile(r"[&<>\x00-\x08\x0b-\x1f\ufffe\uffff]|_(?=x[0-9a-fA-F]{4}_)")   # as they are


def moment():
    """
    Until when updates are in a table that is made now, for who edits it and uploads it again (tables.py). Ask this before anything else.
    What a load does that goes on now is not there yet, but will have been made since it began.
    """
    now = timezone.now()
    busy = Load.objects.filter(state=Load.State.LOADING, state_since__gt=now - Load.LONG).order_by("state_since").first()
    return min(now, busy.state_since) if busy else now


def rows_of(samples):
    """What the table says about each of these samples, in their order: {a column: the value}. Only its page and the moment are not in it."""
    return map(partial(_row, places()), samples.values_list(*ASKED).iterator(chunk_size=2000))


def row_of(sample):
    """The same for one that somebody has read with_everything."""
    return _row(places(), [reduce(lambda thing, name: getattr(thing, name, None), place.split("__"), sample) for place in ASKED])


def _row(there, values):
    row, taxon = dict(zip(MADE_FROM, values)), values[len(MADE_FROM):]
    if row["nameAsGiven"] is None:   # nobody has said what it is
        row |= dict.fromkeys(("nameAsGiven", *FIELDS[Identification].values()), "")
    gone_since, public_from, place = row["removedOn"], row["public"], there.where(row["vialNumber"], row["storageLocation"])
    return row | (_of_our_list(*taxon) if taxon[0] is not None else dict.fromkeys(OF_THE_SPECIES) | {"scientificName": row["nameAsGiven"]}) | {
        "removedOn": gone_since and timezone.localdate(gone_since), "storagePlace": place.way if place else row["storageLocation"],
        "public": "no" if public_from is None else "yes" if public_from <= timezone.now().date() else f"from {public_from}"}   # like Vial.is_public


@lru_cache(maxsize=10_000)   # there are many samples of each species
def _of_our_list(*taxon):
    said = name_of(Identification(taxon=Taxon(**dict(zip(IN_OUR_LIST, taxon)))))
    return {column: said[column] for column in OF_THE_SPECIES}


def write_table(out, samples, count, site, when):
    """
    Write the table of these samples, in their order, into the file `out`. There are `count` of them, `site` is where their pages are, and
    `when` the moment() of it.
    """
    in_a_vial, alone = (urljoin(site, page((kind, 0))).replace("/0/", "/{}/") for kind in (VIAL, RECORD))   # like links.page_of
    when = f"{when.astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC"   # it can be uploaded in another time zone
    rows = (row | {"link": alone.format(row["catalogNumber"]) if row["vialNumber"] is None else in_a_vial.format(row["vialNumber"]),
                   "downloadedOn": when} for row in rows_of(samples))
    without_rows, headings, all_of_it = io.BytesIO(), xl_range(0, 0, 0, len(COLUMNS) - 1), xl_range(0, 0, count, len(COLUMNS) - 1)
    book = xlsxwriter.Workbook(without_rows, {"in_memory": True})
    sheet, heading = _first_sheet(book, 2)
    sheet.set_column(0, len(COLUMNS) - 1, 16)
    _write_row(sheet, 0, COLUMNS, heading)
    sheet.autofilter(all_of_it)
    sheet.ignore_errors({"number_stored_as_text": all_of_it})   # no green corner on a field number
    _explain(book, heading, {column: (what,) for column, what in COLUMNS.items()}, "What it is")
    book.close()
    with ZipFile(without_rows) as made, ZipFile(out, "w", ZIP_DEFLATED) as file:
        for part in made.infolist():
            if part.filename != "xl/worksheets/sheet1.xml":
                file.writestr(part, made.read(part))
                continue
            before, after = made.read(part).decode().replace(f'<dimension ref="{headings}"/>', f'<dimension ref="{all_of_it}"/>').split("</sheetData>")
            with io.TextIOWrapper(file.open(part, "w"), encoding="utf-8", newline="") as lines:
                lines.write(before)
                lines.writelines(_lines(rows))
                lines.write(f"</sheetData>{after}")


def _lines(rows):
    """The rows under the headings, as they stand in the file."""
    letters, cell = [*map(xl_col_to_name, range(len(COLUMNS)))], cache(_cell)   # most of a table is the same in many rows
    for line, row in enumerate(rows, 2):
        cells = [f'<c r="{letter}{line}{cell(value)}' for letter, value in zip(letters, map(row.get, COLUMNS)) if value is not None and value != ""]
        yield f'<row r="{line}">{"".join(cells)}</row>'


def _cell(value):
    """What stands behind the address of a cell. Numbers are numbers, and all the rest is a text, also when it looks like a formula."""
    if isinstance(value, (int, float)):
        return f'"><v>{value:.16G}</v></c>'
    text = NOT_IN_THE_FILE.sub(_as_it_is_written, str(value)[:LONGEST])
    keep = ' xml:space="preserve"' if text != text.strip() else ""
    return f'" t="inlineStr"><is><t{keep}>{text}</t></is></c>'


def _as_it_is_written(found):
    return {"&": "&amp;", "<": "&lt;", ">": "&gt;"}.get(found[0]) or f"_x{ord(found[0]):04X}_"   # Excel reads that as the letter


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


def _write_row(sheet, line, texts, form=None):
    """As texts, also what looks like a link."""
    for column, text in enumerate(texts):
        if text:
            sheet.write_string(line, column, text, form)
