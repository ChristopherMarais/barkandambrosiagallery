"""
Loading a copy of the lab's database (docs/samples.md), in three steps:

1. receive(): take what we keep out of the file. Nothing else in it is read, so the lab's passwords and email addresses
   get no further than the upload, and the file itself is not kept.
2. check(): say what loading would do. It does all of it, writes down what happened, and undoes it.
3. bring_in(): do it, once somebody has said so (say_yes). All of it or nothing.

do() is the work for both: it brings our copy of the lab's rows (rows.py) up to date, makes the samples from them again, and puts back
into them what was edited here (merging.py). Nothing the lab ever had is deleted: a row that is gone there is marked.
"""
import gzip
import io
import json
import logging
import sqlite3
import time
from collections import Counter
from copy import copy
from itertools import chain, islice

from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.utils import timezone

from beetlesgallery.beetles_app import staging
from beetlesgallery.beetles_app.templatetags.beetle_tags import digit_groups_text

from . import dump, files, locking
from .at_the_lab import OF_THE_NAME, OF_THE_SAMPLE, PROJECT_NAMES, RECORDS, TABLES, WHOLE_NUMBERS, Reader, letters, whole
from .merging import HERE, LAB, EditedHere, unanswered
from .models import Event, Identification, Load, Name, Project, Sample, SwitchDay, Update, Vial
from .names import OurNames, look_up_all, settle
from .rows import Row, all_rows, put_rows, rows_with

logger = logging.getLogger(__name__)

ROWS_AT_ONCE = VIALS_AT_ONCE = 500
MANY_GONE, MANY_UPDATED = 0.01, 0.2   # parts of the samples here: more than this is worth a warning
LISTED = 500                          # how many odd things a report names; it always says how many there are
ENDED = "Samples are entered here now, so copies of the lab's database are not loaded any more."
# A file can be made to become much more than it is, or to keep the server busy. The lab's own is far from all of these.
LONGEST = 1_000_000                   # bytes in one value
MOST = 300_000_000                    # letters in all that is taken
SECONDS = 60                          # to read it


class Unusable(files.Unknown):
    """The file cannot be loaded. A `report` says more."""

    def __init__(self, text, report=None):
        super().__init__(text.replace("\0", " ")[:300])   # it can have a value of the file in it
        self.report = report


# 1. Take what we keep out of the file

def receive(name, data, user, kind=files.SQLITE):
    """
    A file with the lab's database, its name and what files.opened() says about it: keep what we need and put the check in the queue. Says
    Unusable when there is nothing to keep.
    """
    if staging.is_public():
        raise PermissionDenied("The lab's samples never go to a staging site that anybody may get into.")
    content, about_it = take(data, kind)
    with transaction.atomic():
        waiting = (Load.State.CHECKING, Load.State.CHECKED)
        for pk in Load.objects.filter(kind=Load.Kind.COPY, state__in=waiting).values_list("pk", flat=True):
            Load.move(pk, waiting, Load.State.DISCARDED)   # one waits at a time
        load = Load.objects.create(file_name=name[:255], by=user, content=content, report=about_it | {"zone": timezone.get_current_timezone_name()})
    from .tasks import check_load_task
    transaction.on_commit(lambda: check_load_task.delay(load.pk))
    return load


def take(data, kind=files.SQLITE):
    """What we keep of a copy of the lab's database, packed, and what to know about the rest of it."""
    stop_at, there = time.monotonic() + SECONDS, None
    try:
        there, more = dump.read(data, SECONDS) if kind == files.DUMP else (_of_sqlite(data), {})
        there.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, LONGEST)
        there.set_progress_handler(lambda: time.monotonic() > stop_at, 100_000)   # yes: stop
        if kind == files.SQLITE and there.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
            raise Unusable("The file is damaged. Please make the copy again.")
        return pack(there), about(there) | more
    except dump.Unreadable as problem:
        raise Unusable(str(problem)) from problem
    except sqlite3.DataError as error:
        raise Unusable("There is a value in the file that is too long.") from error
    except sqlite3.DatabaseError as error:
        if time.monotonic() > stop_at:
            raise Unusable("It takes too long to read the file.") from error
        raise Unusable("The file is damaged. Please make the copy again.") from error
    finally:
        if there:
            there.close()


def _of_sqlite(data):
    """An SQLite file as a database in memory. Nothing in somebody's file gets to run."""
    if data[18:20] == b"\2\2":   # it says that new values go to a second file first (WAL), and then SQLite does not open it in memory
        data = data[:18] + b"\1\1" + data[20:]
    there = sqlite3.connect(":memory:")
    there.deserialize(data)
    for rule in ("trusted_schema = OFF", "ignore_check_constraints = ON"):
        there.execute(f"PRAGMA {rule}")
    return there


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
            report = work(load)
            transaction.set_rollback(True)
        content = {"content": load.content} if load.kind in Load.TABLES else {}   # of a table that is only what is needed of it now
        Load.move(pk, [Load.State.CHECKING], Load.State.CHECKED, report=report, **content)
    except Unusable as problem:
        _failed(load, problem)
    except Exception:
        logger.exception("Checking load %s stopped", pk)
        Load.move(pk, [Load.State.CHECKING], Load.State.FAILED, problem="The check stopped with an error.")


def _failed(load, problem):
    report = {"report": problem.report} if problem.report else {}
    Load.move(load.pk, [load.state], Load.State.FAILED, problem=str(problem), **report)


def warnings_about(report, here):
    """What somebody should think about before loading this file. `here` is what samples_here() said before it."""
    said = []
    records = next(table for table in report["tables"] if table["table"] == RECORDS)
    if (report["newest"] or "") < (here["newest"] or ""):
        said.append("This file is older than the samples here. Loading it brings old values back.")
    if records["gone"] > here["count"] * MANY_GONE:
        said.append(f"{digit_groups_text(records['gone'])} of the {digit_groups_text(here['count'])} samples here are not in this "
                    "file. Loading it removes them here too. They come back with a file that has them.")
    if records["updated"] > here["count"] * MANY_UPDATED:
        said.append(f"{digit_groups_text(records['updated'])} of the {digit_groups_text(here['count'])} samples here would be "
                    "updated. That is a lot: is this the right file?")
    if report["new_columns"]:
        said.append(f"The lab has columns that are not copied yet: {', '.join(report['new_columns'])}.")
    return said


# 3. Do it

def say_yes(pk, answers, by):
    """
    Somebody wants to load it, with these answers to what it asks: {the key of a question: one of its choices}. Says how many questions are
    still open: then the answers are kept, and it goes on waiting. None when it does not wait for anybody.
    """
    with transaction.atomic():
        load = Load.objects.defer("content").select_for_update().filter(pk=pk, state=Load.State.CHECKED).first()
        if load is None:
            return None
        for question in load.report.get("questions", ()):
            if answers.get(question["key"]) in question.get("choices", (HERE, LAB)):
                question["answer"] = load.answers[question["key"]] = answers[question["key"]]
        after = Load.State.CHECKED if (still_open := unanswered(load.report)) else Load.State.LOADING
        Load.move(pk, [Load.State.CHECKED], after, by=by, answers=load.answers, report=load.report)
        if not still_open:
            from .tasks import bring_in_task
            transaction.on_commit(lambda: bring_in_task.delay(pk))
        return still_open


def bring_in(pk):
    load = None
    try:
        with transaction.atomic():
            load = Load.objects.select_for_update().filter(pk=pk, state=Load.State.LOADING).first()
            if load is None:   # discarded in the meantime, or done already
                return
            report = work(load)
            if ask := unanswered(report):   # somebody edited something here since the check
                transaction.set_rollback(True)
            else:
                Load.move(pk, [Load.State.LOADING], Load.State.LOADED, report=report)
        if ask:
            Load.move(pk, [Load.State.LOADING], Load.State.CHECKED, report=report)
    except Unusable as problem:
        _failed(load, problem)
    except Exception:
        logger.exception("Loading %s stopped", pk)
        Load.move(pk, [Load.State.LOADING], Load.State.FAILED, problem="Loading stopped with an error.")


# The work

def work(load):
    """A table goes the same way (tables.py, adding.py). A day is that of who sent the file, like on every page."""
    from . import adding, tables
    with timezone.override(load.report.get("zone", "UTC")):
        return {Load.Kind.COPY: do, Load.Kind.TABLE: tables.do, Load.Kind.NEW: adding.do}[load.kind](load)


def do(load):
    """Bring everything up to date with the file, and say what happened."""
    locking.for_a_load()
    if SwitchDay.objects.exists():
        raise Unusable(ENDED)
    here, edited = samples_here(), EditedHere(load.answers)
    report = load.report | compare(load) | make_samples(edited) | edited.finish(load)
    connection.check_constraints()   # now, because the check never gets to the end where the database does it
    return report | {"warnings": warnings_about(report, here)}


def samples_here():
    """How many samples are here, and when the last of them was updated at the lab."""
    copy = last_copy()
    return {"count": Sample.objects.filter(gone_since=None).count(), "newest": copy and copy.report.get("newest")}


def last_copy():
    """The load that brought the last copy of the lab's database, or None."""
    return Load.objects.defer("content").filter(kind=Load.Kind.COPY, state=Load.State.LOADED).order_by("-state_since").first()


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
            numbers = {row.number for row in some}
            if len(numbers) < len(some) or numbers & seen:
                raise Unusable(f"The table {name} has the same number twice.")
            seen |= numbers
            different = list(differences(name, some))
            for kind, _, values in different:
                counts[kind] += 1
                if name == RECORDS:
                    fields.update(values.keys())
            save(load, name, different)
        now = timezone.now()
        gone = ((Update.Kind.GONE, row._replace(gone_since=now), {}) for row in all_rows(name)
                if row.number not in seen and not row.gone_since)
        while some := list(islice(gone, ROWS_AT_ONCE)):
            counts[Update.Kind.GONE] += len(some)
            save(load, name, some)
        tables.append({"table": name, "rows": total, **{kind: counts[kind] for kind in Update.Kind.values}})
    return {"tables": tables, "fields": fields.most_common()}


def tables_of(load):
    """What pack() made, one table after the other: (its name, its rows, how many)."""
    with gzip.open(io.BytesIO(load.content), "rt", encoding="utf-8") as lines:
        for line in lines:
            name, total = json.loads(line)
            yield name, map(json.loads, islice(lines, total)), total


def as_row(name, row):
    """A row of the file as a Row, so without what is not filled in."""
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
    return Row(number, row)


def differences(name, some):
    """The rows that are not the same as ours: (what happened to it, the row, {column: [what it was, what it is]})."""
    ours = rows_with(name, [row.number for row in some])
    for row in some:
        old = ours.get(row.number)
        if old is None:
            yield Update.Kind.ADDED, row, {}
            continue
        values = {column: [old.values.get(column), row.values.get(column)] for column in TABLES[name].columns
                  if differ(old.values.get(column), row.values.get(column))}
        if old.gone_since:
            yield Update.Kind.BACK, row, values
        elif values:
            yield Update.Kind.UPDATED, row, values


def differ(old, new):
    """12 and "12" are the same, and so are "" and nothing: that depends on what made the file, not on the lab."""
    return old != new and str("" if old is None else old) != str("" if new is None else new)


def save(load, name, different):
    """Add these rows or bring them up to date, and keep what they were. There is nothing to keep about a new one."""
    put_rows(name, [row for _, row, _ in different])
    Update.objects.bulk_create(Update(load=load, table=name, number=row.number, kind=kind, values=values)
                               for kind, row, values in different if kind != Update.Kind.ADDED)


# Then the samples

class Making:
    """What the lab's rows become here. Nothing of it is in the database yet."""

    def __init__(self, reader, projects, names, ours):
        self.reader, self.projects, self.names, self.ours = reader, projects, names, ours
        self.written = {letters(names[number].name): names[number] for number in sorted(names, reverse=True)}   # of two that are the same the first

    def without_a_word(self):
        """The same, for rows that are not in this copy any more: the report has nothing to say about those."""
        reader = copy(self.reader)
        reader.odd, reader.disagree, reader.no_place = [], [], Counter()
        return Making(reader, self.projects, self.names, self.ours)

    def vial(self, rows):
        """A vial with its event, from its rows, and what each of these says: [(the row, {field: value})]."""
        event, vial, samples = self.reader.vial(rows)
        project = self.projects.get(vial.pop("project"))
        return Event(id=rows[0].number, **event), Vial(id=rows[0].number, project_id=project, **vial), samples

    def beetle(self, row, said):
        """A beetle in it, and what it is said to be: an Identification, or None."""
        sample = Sample(id=row.number, gone_since=row.gone_since, **{field: said[field] for field in OF_THE_SAMPLE})
        given = {field: said[field] for field in OF_THE_NAME}
        if not any(given.values()):
            return sample, None
        name = self.name(row.values.get("taxonID"), given["scientificName"])
        return sample, Identification(id=row.number, sample_id=row.number, name_id=name.pk, taxon_id=name.taxon_id, **given)

    def name(self, number, written):
        """The Name with this number, or else the one that is written there: that can be from here. Or what it can be, when it is neither."""
        return (self.names.get(number) or written and self.written.get(letters(written))
                or settle(Name(), self.ours.find({"scientificName": written}), self.ours.ids))


def make_samples(edited):
    """
    Make the samples from the lab's rows, all of them again, with what was `edited` here (merging.EditedHere). Their numbers stay the same
    from one time to the next: a sample has the lab's record number, a vial the lowest record number in it, and an event the number of its
    first vial. What people decided about the lab's names stays as well.
    """
    reader, ours = Reader(all_rows), OurNames()
    names, _ = look_up_all(ours)
    making = Making(reader, bring_projects_up_to_date(reader.projects), names, ours)
    edited.read_by(making)
    with connection.cursor() as cursor:
        for model in (Identification, Sample, Vial, Event):   # not TRUNCATE: people go on reading what was there
            cursor.execute(f"DELETE FROM {model._meta.db_table}")
    to_decide = Counter()   # {a name that has no entry in our list yet: its samples}
    vials, events, made, events_here = iter(reader.vials), {}, Counter(), set()   # `made` leaves out the samples that were removed, like all pages
    while some := list(islice(vials, VIALS_AT_ONCE)):
        rows, new = rows_with(RECORDS, chain.from_iterable(some)), {Event: [], Vial: [], Sample: [], Identification: []}
        for its_rows in ([rows[number] for number in numbers] for numbers in some):
            event, vial, samples = making.vial(its_rows)
            edited.into_vial(event, vial, its_rows)
            vial.event_id = events.setdefault(event.all_about_it, event.pk) if event.is_known else event.pk
            if vial.event_id == event.pk:
                event.derive()
                new[Event].append(event)
            new[Vial].append(vial)
            here = 0
            for row, said in samples:
                sample, said = making.beetle(row, said)
                sample.vial_id = vial.pk
                all_said = edited.into_beetle(sample, said, row)
                new[Sample].append(sample)
                new[Identification] += all_said
                if sample.gone_since:
                    continue
                here += 1
                for one in all_said:
                    if one.is_current and one.taxon_id:
                        made["in_our_list"] += 1
                    elif one.is_current and one.name_id and not names[one.name_id].decided_at:
                        to_decide[one.name_id] += 1
            if here:
                made.update(sample=here, vial=1)
                events_here.add(vial.event_id)
        for model, things in new.items():
            model.objects.bulk_create(things)
    wanted = [making.projects[name] for name in reader.projects]
    Project.objects.exclude(pk__in=wanted).filter(vials=None).delete()   # one that somebody chose here stays for as long as a vial has it
    made.update(sample=0, vial=0, event=len(events_here), in_our_list=0, names_to_decide=len(to_decide), samples_to_decide=to_decide.total())   # also when it is 0
    return {"made": made, "no_place": reader.no_place.most_common(),
            **{name: {"count": len(found), "first": found[:LISTED]} for name, found in (("odd", sorted(reader.odd)), ("disagree", reader.disagree))}}


def bring_projects_up_to_date(wanted):
    """
    {the letters of its name: our number for it}, of these ones and all others that are here. They keep their numbers, because addresses of
    pages can have them.
    """
    here = {letters(project.name): project for project in Project.objects.all()}
    for name, values in wanted.items():
        project = here.setdefault(name, Project())
        for field, value in values.items():
            setattr(project, field, value)
        project.save()
    return {name: project.pk for name, project in here.items()}
