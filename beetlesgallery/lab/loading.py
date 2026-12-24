"""
Loading a copy of the lab's database (docs/samples.md), in three steps:

1. receive(): take what we keep out of the file. Nothing else in it is read, so the lab's passwords and email addresses
   get no further than the upload, and the file itself is not kept.
2. check(): say what loading would do. It does all of it, writes down what happened, and undoes it.
3. bring_in(): do it, once somebody has said so. All of it or nothing.

do() is the work for both: it brings our copy of the lab's rows (Row) up to date, and makes the samples from them again.
Nothing the lab ever had is deleted: a row that is gone there is marked.
"""
import gzip
import io
import json
import logging
import sqlite3
import time
from collections import Counter
from itertools import groupby, islice

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.management.color import no_style
from django.db import connection, transaction
from django.db.models import Count, Max
from django.db.models.fields.json import KT
from django.utils import timezone

from beetlesgallery.beetles_app.templatetags.beetle_tags import digit_groups_text

from . import locking
from .at_the_lab import OF_THE_NAME, OF_THE_SAMPLE, PROJECT_NAMES, RECORDS, TABLES, WHOLE_NUMBERS, Reader, letters, vial_number, whole
from .models import Event, Identification, Load, Name, Project, Row, Sample, Update, Vial
from .names import OurNames, look_up_all, settle

logger = logging.getLogger(__name__)

ROWS_AT_ONCE = VIALS_AT_ONCE = 500
MANY_GONE, MANY_UPDATED = 0.01, 0.2   # parts of the samples here: more than this is worth a warning
LISTED = 500                          # how many odd things a report names; it always says how many there are
# A file can be made to become much more than it is, or to keep the server busy. The lab's own is far from all of these.
LONGEST = 1_000_000                   # bytes in one value
MOST = 300_000_000                    # letters in all that is taken
SECONDS = 60                          # to read it


class Unusable(Exception):
    """Something is wrong with the file. The text is for the person who uploaded it."""

    def __init__(self, text):
        super().__init__(text.replace("\0", " ")[:300])   # it can have a value of the file in it


# 1. Take what we keep out of the file

def receive(name, data, user):
    """A file with the lab's database (its name and its bytes): keep what we need and put the check in the queue."""
    if settings.STAGING:
        raise PermissionDenied("The lab's samples never go to the staging site.")
    load = Load(file_name=name[:255], by=user)
    try:
        load.content, load.report = take(data)
    except Unusable as problem:
        load.state, load.problem = Load.State.FAILED, str(problem)
        load.save()
        return load
    with transaction.atomic():
        for waiting in Load.objects.filter(state__in=(Load.State.CHECKING, Load.State.CHECKED)).values_list("pk", flat=True):
            Load.move(waiting, (Load.State.CHECKING, Load.State.CHECKED), Load.State.DISCARDED)   # one waits at a time
        load.save()
    from .tasks import check_load_task
    transaction.on_commit(lambda: check_load_task.delay(load.pk))
    return load


def take(data):
    """What we keep of an SQLite file with the lab's database, packed, and what to know about the rest of it."""
    if not data.startswith(b"SQLite format 3\0"):
        raise Unusable("This is not an SQLite database.")
    if data[18:20] == b"\2\2":   # it says that new values go to a second file first (WAL), and then SQLite does not open it in memory
        data = data[:18] + b"\1\1" + data[20:]
    copy, stop_at = sqlite3.connect(":memory:"), time.monotonic() + SECONDS
    try:
        copy.deserialize(data)
        copy.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, LONGEST)
        copy.set_progress_handler(lambda: time.monotonic() > stop_at, 100_000)   # yes: stop
        for rule in ("trusted_schema = OFF", "ignore_check_constraints = ON"):   # nothing in somebody's file gets to run
            copy.execute(f"PRAGMA {rule}")
        if copy.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
            raise Unusable("The file is damaged. Please make the copy again.")
        return pack(copy), about(copy)
    except sqlite3.DataError as error:
        raise Unusable("There is a value in the file that is too long.") from error
    except sqlite3.DatabaseError as error:
        if time.monotonic() > stop_at:
            raise Unusable("It takes too long to read the file.") from error
        raise Unusable("The file is damaged. Please make the copy again.") from error
    finally:
        copy.close()


def pack(copy):
    """Our tables and columns: for each table a line [its name, the number of rows], and then a line for every row."""
    packed, tables, left = io.BytesIO(), tables_in(copy), MOST
    with gzip.open(packed, "wt", encoding="utf-8", compresslevel=6) as out:
        for name, table in TABLES.items():
            if name not in tables:
                raise Unusable(f"The table {name} is not in the file.")
            columns, there = [table.number, *table.columns], columns_in(copy, name)
            if missing := [column for column in columns if column not in there]:
                raise Unusable(f"The table {name} in the file has no {', '.join(missing)}.")
            rows = copy.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
            if name == RECORDS and not rows:
                raise Unusable("There are no samples in the file.")
            print(json.dumps([name, rows]), file=out)
            for row in copy.execute(f"""SELECT {', '.join(f'"{column}"' for column in columns)} FROM "{name}" """):
                try:
                    line = json.dumps(row, allow_nan=False)
                except (TypeError, ValueError):
                    raise Unusable(f"The table {name} holds something that is not text or a number.") from None
                print(line, file=out)
                left -= len(line)
                if left < 0:
                    raise Unusable("There is more in the file than can be loaded.")
    return packed.getvalue()


def about(copy):
    """When the samples were last updated at the lab, and what else is in the file: nothing new should go unnoticed."""
    newest = copy.execute(f'SELECT max("dateLastModified") FROM "{RECORDS}"').fetchone()[0]
    new_columns, other_tables = [], []
    for name in tables_in(copy):
        if table := TABLES.get(name):
            known = {table.number, *table.columns, *table.left_out}
            new_columns += [f"{name}.{column}" for column in columns_in(copy, name) if column not in known]
        elif not name.startswith("sqlite_"):
            quoted = name.replace('"', '""')
            if rows := copy.execute(f'SELECT count(*) FROM "{quoted}"').fetchone()[0]:
                other_tables.append([name, rows])
    return {"newest": newest and str(newest).replace("\0", " ")[:19], "new_columns": new_columns, "other_tables": other_tables}


def tables_in(copy):
    return [name for (name,) in copy.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]


def columns_in(copy, table):
    return [name for (name,) in copy.execute("SELECT name FROM pragma_table_info(?)", [table])]


# 2. Say what loading would do

def check(pk):
    load = Load.objects.filter(pk=pk, state=Load.State.CHECKING).first()
    if load is None:   # discarded in the meantime
        return
    try:
        with transaction.atomic():
            report = do(load)
            transaction.set_rollback(True)
    except Unusable as problem:
        Load.move(pk, [Load.State.CHECKING], Load.State.FAILED, problem=str(problem))
    except Exception:
        logger.exception("Checking load %s stopped", pk)
        Load.move(pk, [Load.State.CHECKING], Load.State.FAILED, problem="The check stopped with an error.")
    else:
        Load.move(pk, [Load.State.CHECKING], Load.State.CHECKED, report=report)


def warnings_about(report, here):
    """What somebody should think about before loading this file. `here` is what samples_here() said before it."""
    said = []
    records = next(table for table in report["tables"] if table["table"] == RECORDS)
    if (report["newest"] or "") < (here["newest"] or ""):
        said.append("This file is older than the samples here. Loading it brings old values back.")
    if records["gone"] > here["count"] * MANY_GONE:
        said.append(f"{digit_groups_text(records['gone'])} of the {digit_groups_text(here['count'])} samples here are not in this "
                    "file. They stay here, marked as no longer at the lab.")
    if records["updated"] > here["count"] * MANY_UPDATED:
        said.append(f"{digit_groups_text(records['updated'])} of the {digit_groups_text(here['count'])} samples here would be "
                    "updated. That is a lot: is this the right file?")
    if report["new_columns"]:
        said.append(f"The lab has columns that are not copied yet: {', '.join(report['new_columns'])}.")
    return said


# 3. Do it

def bring_in(pk):
    try:
        with transaction.atomic():
            load = Load.objects.select_for_update().filter(pk=pk, state=Load.State.LOADING).first()
            if load is None:   # discarded in the meantime, or done already
                return
            Load.move(pk, [Load.State.LOADING], Load.State.LOADED, report=do(load))
            with connection.cursor() as cursor:   # what is added here later gets the next number
                for line in connection.ops.sequence_reset_sql(no_style(), [Event, Vial, Sample, Identification]):
                    cursor.execute(line)
    except Exception:
        logger.exception("Loading %s stopped", pk)
        Load.move(pk, [Load.State.LOADING], Load.State.FAILED, problem="Loading stopped with an error.")


# The work

def do(load):
    """Bring everything up to date with the file, and say what happened."""
    locking.for_a_load()
    here = samples_here()
    report = load.report | compare(load) | make_samples()
    connection.check_constraints()   # now, because the check never gets to the end where the database does it
    return report | {"warnings": warnings_about(report, here)}


def samples_here():
    """How many samples of the lab are here, and when the last of them was updated at the lab."""
    return Row.objects.filter(table=RECORDS, gone_since=None).aggregate(
        count=Count("id"), newest=Max(KT("values__dateLastModified")))


# First our copy of the lab's rows

def compare(load):
    """
    Put the rows of the file next to those we have, and bring ours up to date. Counts for each table what is added, updated,
    gone and back, and in how many samples each field is different.
    """
    tables, fields = [], Counter()
    for name, rows, total in tables_of(load):
        counts, seen = Counter(), set()
        while some := [as_row(name, row) for row in islice(rows, ROWS_AT_ONCE)]:
            numbers = {number for number, _ in some}
            if len(numbers) < len(some) or numbers & seen:
                raise Unusable(f"The table {name} has the same number twice.")
            seen |= numbers
            different = list(differences(name, some))
            for kind, _, _, values in different:
                counts[kind] += 1
                if name == RECORDS:
                    fields.update(values.keys())
            save(load, name, different)
        gone = set(Row.objects.filter(table=name, gone_since=None).values_list("number", flat=True)) - seen
        counts[Update.Kind.GONE] = len(gone)
        mark_gone(load, name, sorted(gone))
        tables.append({"table": name, "rows": total, **{kind: counts[kind] for kind in Update.Kind.values}})
    return {"tables": tables, "fields": fields.most_common()}


def tables_of(load):
    """What pack() made, one table after the other: (its name, its rows, how many)."""
    with gzip.open(io.BytesIO(load.content), "rt", encoding="utf-8") as lines:
        for line in lines:
            name, total = json.loads(line)
            yield name, map(json.loads, islice(lines, total)), total


def as_row(name, row):
    """A row of the file as (its number, {column: value}), without what is not filled in."""
    number, *values = row
    number = whole(number)
    lowest = 1 if name == RECORDS else 0   # the number of a sample is its id here
    if type(number) is not int or not lowest <= number < 2 ** 31:
        raise Unusable(f"The table {name} has a row with the number {number}.")
    row = {column: whole(value) if column in WHOLE_NUMBERS else value
           for column, value in zip(TABLES[name].columns, values) if value is not None}
    for column, value in row.items():
        if isinstance(value, str) and "\0" in value:
            raise Unusable(f"The table {name}, row {number}: the text in {column} is damaged.")
        if column in PROJECT_NAMES and len(str(value)) > 255:
            raise Unusable(f"The table {name}, row {number}: the text in {column} is longer than 255 letters.")
    return number, row


def differences(name, some):
    """The rows that are not the same as ours: (what happened to it, its number, the row, {column: [what it was, what it is]})."""
    ours = {row.number: row for row in Row.objects.filter(table=name, number__in=[number for number, _ in some])}
    for number, row in some:
        old = ours.get(number)
        if old is None:
            yield Update.Kind.ADDED, number, row, {}
            continue
        values = {column: [old.values.get(column), row.get(column)] for column in TABLES[name].columns
                  if differ(old.values.get(column), row.get(column))}
        if old.gone_since:
            yield Update.Kind.BACK, number, row, values
        elif values:
            yield Update.Kind.UPDATED, number, row, values


def differ(old, new):
    """12 and "12" are the same: that depends on who made the file, not on the lab."""
    return old != new and (old is None or new is None or str(old) != str(new))


def save(load, name, different):
    """Add these rows or bring them up to date, and keep what they were."""
    Row.objects.bulk_create(
        [Row(table=name, number=number, values=row) for _, number, row, _ in different],
        update_conflicts=True, unique_fields=["table", "number"], update_fields=["values", "gone_since"])
    Update.objects.bulk_create(
        Update(load=load, table=name, number=number, kind=kind, values=values) for kind, number, _, values in different)


def mark_gone(load, name, numbers):
    Row.objects.filter(table=name, number__in=numbers).update(gone_since=timezone.now())
    Update.objects.bulk_create(
        (Update(load=load, table=name, number=number, kind=Update.Kind.GONE) for number in numbers), batch_size=ROWS_AT_ONCE)


# Then the samples

def make_samples():
    """
    Make the samples from the lab's rows, all of them again. Their numbers stay the same from one time to the next: a sample has
    the lab's record number, a vial the lowest record number in it, and an event the number of its first vial. What people
    decided about the lab's names stays as well.
    """
    reader = Reader(lambda name: Row.objects.filter(table=name).order_by("number").values_list("number", "values").iterator())
    with connection.cursor() as cursor:
        for model in (Identification, Sample, Vial, Event):   # not TRUNCATE: people go on reading what was there
            cursor.execute(f"DELETE FROM {model._meta.db_table}")
    projects = bring_projects_up_to_date(reader.projects)
    ours = OurNames()
    names, _ = look_up_all(ours)
    to_decide = Counter()   # {a name that has no entry in our list yet: its samples}
    rows = Row.objects.filter(table=RECORDS).order_by("values__uffeVialID", "number").iterator()
    vials = (list(some) for _, some in groupby(rows, key=lambda row: vial_number(row.values) or f"record {row.number}"))
    events, made = {}, Counter(projects=len(projects))
    while some := list(islice(vials, VIALS_AT_ONCE)):
        new = {Event: [], Vial: [], Sample: [], Identification: []}
        for event, vial, samples in map(reader.vial, some):
            number = samples[0][0].number
            # Vials are from one event when all about it is the same, and it is known where and when it was, and who was there.
            known = event["locality"] and event["recordedBy"] and all(len(day) == 10 for day in event["eventDate"].split("/"))
            first = events.setdefault(tuple(event.values()), number) if known else number
            if first == number:
                new[Event].append(Event(id=number, **event))
                new[Event][-1].derive()
            project = projects.get(vial.pop("project"))
            new[Vial].append(Vial(id=number, event_id=first, project_id=project, **vial))
            made["in vials" if vial["number"] else "not in vials"] += len(samples)
            for row, said in samples:
                new[Sample].append(Sample(id=row.number, vial_id=number, gone_since=row.gone_since,
                                          **{field: said[field] for field in OF_THE_SAMPLE}))
                given = {field: said[field] for field in OF_THE_NAME}
                if any(given.values()):
                    name = names.get(row.values.get("taxonID"))   # or one that is not in the lab's list
                    name = name or settle(Name(), ours.find({"scientificName": given["scientificName"]}), ours.ids)
                    new[Identification].append(
                        Identification(id=row.number, sample_id=row.number, name_id=name.pk, taxon_id=name.taxon_id, **given))
                    if name.taxon_id:
                        made["in_our_list"] += 1
                    elif name.pk and not name.decided_at:
                        to_decide[name.pk] += 1
        for model, things in new.items():
            model.objects.bulk_create(things)
            made[model._meta.model_name] += len(things)
    made.update(in_our_list=0, names_to_decide=len(to_decide), samples_to_decide=to_decide.total())   # also when it is 0
    return {"made": made, "no_place": reader.no_place.most_common(),
            **{name: {"count": len(found), "first": found[:LISTED]} for name, found in (("odd", sorted(reader.odd)), ("disagree", reader.disagree))}}


def bring_projects_up_to_date(wanted):
    """{the letters of its name: our number for it}. They keep their numbers, because addresses of pages can have them."""
    here = {letters(project.name): project for project in Project.objects.all()}
    ours = {}
    for name, values in wanted.items():
        project = here.pop(name, None) or Project()
        for field, value in values.items():
            setattr(project, field, value)
        project.save()
        ours[name] = project.pk
    Project.objects.filter(pk__in=[project.pk for project in here.values()]).delete()
    return ours
