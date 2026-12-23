"""
Loading a copy of the lab's database (docs/samples.md), in three steps:

1. receive(): take what we keep out of the file. Nothing else in it is read, so the lab's passwords and email addresses
   get no further than the upload, and the file itself is not kept.
2. check(): compare that with what is here, and say what loading would do. Nothing is written.
3. bring_in(): do it, once somebody has said so. All of it or nothing.

check() and bring_in() are the same walk through the rows, compare(), without and with writing. So a load does what the
check said. Nothing is ever deleted: a row that is gone at the lab is marked.
"""
import gzip
import io
import json
import logging
import sqlite3
from collections import Counter
from decimal import Decimal
from itertools import islice

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import connection, models, transaction
from django.db.models import Max, OuterRef, Subquery
from django.utils import timezone

from beetlesgallery.beetles_app.templatetags.beetle_tags import digit_groups_text

from .models import LabTable, Load, Sample, Taxon, Update

logger = logging.getLogger(__name__)

TABLES = {model.LAB_TABLE: model for model in LabTable.__subclasses__()}   # in the order of models.py: names, then samples
ROWS_AT_ONCE = 500
MANY_GONE, MANY_UPDATED = 0.01, 0.2   # parts of the samples here: more than this is worth a warning


class Unusable(Exception):
    """Something is wrong with the file. The text is for the person who uploaded it."""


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
    copy = sqlite3.connect(":memory:")
    try:
        copy.deserialize(data)
        copy.execute("PRAGMA trusted_schema = OFF")   # nothing in somebody's file gets to run
        if copy.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
            raise Unusable("The file is damaged. Please make the copy again.")
        return pack(copy), about(copy)
    except sqlite3.DatabaseError as error:
        raise Unusable("The file is damaged. Please make the copy again.") from error
    finally:
        copy.close()


def pack(copy):
    """Our tables and columns: for each table a line [its name, the number of rows], and then a line for every row."""
    def refuse(value):
        raise Unusable(f"The table {table} holds something that is not text or a number.")

    packed, tables = io.BytesIO(), tables_in(copy)
    with gzip.open(packed, "wt", encoding="utf-8", compresslevel=6) as out:
        for table, model in TABLES.items():
            if table not in tables:
                raise Unusable(f"The table {table} is not in the file.")
            names, there = [model.LAB_NAMES.get(name, name) for name in model.lab_fields()], columns_in(copy, table)
            if missing := [name for name in names if name not in there]:
                raise Unusable(f"The table {table} in the file has no {', '.join(missing)}.")
            rows = copy.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
            if model is Sample and not rows:
                raise Unusable("There are no samples in the file.")
            print(json.dumps([table, rows]), file=out)
            for row in copy.execute(f"""SELECT {', '.join(f'"{name}"' for name in names)} FROM "{table}" """):
                print(json.dumps(row, default=refuse), file=out)
    return packed.getvalue()


def about(copy):
    """When the samples were last updated at the lab, and what else is in the file: nothing new should go unnoticed."""
    newest = copy.execute(f'SELECT max("dateLastModified") FROM "{Sample.LAB_TABLE}"').fetchone()[0]
    new_columns, other_tables = [], []
    for name in tables_in(copy):
        if model := TABLES.get(name):
            known = {*(model.LAB_NAMES.get(field, field) for field in model.lab_fields()), *model.LAB_LEFT_OUT}
            new_columns += [f"{name}.{column}" for column in columns_in(copy, name) if column not in known]
        elif not name.startswith("sqlite_"):
            quoted = name.replace('"', '""')
            if rows := copy.execute(f'SELECT count(*) FROM "{quoted}"').fetchone()[0]:
                other_tables.append([name, rows])
    return {"newest": newest, "new_columns": new_columns, "other_tables": other_tables}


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
        report = load.report | compare(load)
        report["warnings"] = warnings_about(report)
    except Unusable as problem:
        Load.move(pk, [Load.State.CHECKING], Load.State.FAILED, problem=str(problem))
    except Exception:
        logger.exception("Checking load %s stopped", pk)
        Load.move(pk, [Load.State.CHECKING], Load.State.FAILED, problem="The check stopped with an error.")
    else:
        nothing_new = not any(table[kind] for table in report["tables"] for kind in Update.Kind.values)
        Load.move(pk, [Load.State.CHECKING], Load.State.LOADED if nothing_new else Load.State.CHECKED, report=report)


def warnings_about(report):
    """What somebody should think about before loading this file."""
    said = []
    here = Sample.objects.filter(gone_since=None).count()
    newest_here = Sample.objects.aggregate(newest=Max("dateLastModified"))["newest"] or ""
    samples = next(table for table in report["tables"] if table["table"] == Sample.LAB_TABLE)
    if (report["newest"] or "") < newest_here:
        said.append("This file is older than the samples here. Loading it brings old values back.")
    if samples["gone"] > here * MANY_GONE:
        said.append(f"{digit_groups_text(samples['gone'])} of the {digit_groups_text(here)} samples here are not in this file. "
                    "They stay here, marked as no longer at the lab.")
    if samples["updated"] > here * MANY_UPDATED:
        said.append(f"{digit_groups_text(samples['updated'])} of the {digit_groups_text(here)} samples here would be updated. "
                    "That is a lot: is this the right file?")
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
            with connection.cursor() as cursor:   # others can go on reading; whoever wants to write waits
                cursor.execute(f"LOCK TABLE {Sample._meta.db_table} IN SHARE ROW EXCLUSIVE MODE")
            report = load.report | compare(load, write=True)
            Load.move(pk, [Load.State.LOADING], Load.State.LOADED, report=report)
    except Exception:
        logger.exception("Loading %s stopped", pk)
        Load.move(pk, [Load.State.LOADING], Load.State.FAILED, problem="Loading stopped with an error.")


# The walk through the rows, for both

def compare(load, write=False):
    """
    Put the rows of a load next to ours and count, for each table, what is added, updated, gone and back; and in how
    many samples each field is different. With `write`, our tables follow along the way.
    """
    tables, fields = [], Counter()
    for model, rows, total in tables_of(load):
        counts, seen = Counter(), set()
        while some := [as_ours(model, row) for row in islice(rows, ROWS_AT_ONCE)]:
            numbers = {row[model.LAB_KEY] for row in some}
            if len(numbers) < len(some) or numbers & seen:
                raise Unusable(f"The table {model.LAB_TABLE} has the same number twice.")
            seen |= numbers
            different = list(differences(model, some))
            for kind, _, values in different:
                counts[kind] += 1
                if model is Sample:
                    fields.update(values.keys())
            if write and different:
                save(load, model, different)
        gone = set(model.objects.filter(gone_since=None).values_list(model.LAB_KEY, flat=True)) - seen
        counts[Update.Kind.GONE] = len(gone)
        if write and gone:
            mark_gone(load, model, sorted(gone))
        tables.append({"table": model.LAB_TABLE, "rows": total, **{kind: counts[kind] for kind in Update.Kind.values}})
    if write:   # a name that is only now in the species list belongs to samples that were here already
        Sample.objects.filter(taxon=None, taxonID__in=Taxon.objects.values("taxonID")).update(
            taxon=Subquery(Taxon.objects.filter(taxonID=OuterRef("taxonID")).values("id")))
    return {"tables": tables, "fields": fields.most_common()}


def tables_of(load):
    """What pack() made, one table after the other: (our table, its rows, how many)."""
    with gzip.open(io.BytesIO(load.content), "rt", encoding="utf-8") as lines:
        for line in lines:
            table, total = json.loads(line)
            yield TABLES[table], map(json.loads, islice(lines, total)), total


def as_ours(model, row):
    """A row of the file as {field: value}, each value as our column keeps it."""
    values = {}
    for name, value in zip(model.lab_fields(), row):
        try:
            values[name] = fitted(model._meta.get_field(name), value)
        except (ValueError, ArithmeticError):
            raise Unusable(f"The table {model.LAB_TABLE}, row {row[0]}: the value of {name} does not fit.") from None
    return values


def fitted(field, value):
    """ValueError or ArithmeticError when Postgres could not keep the value in this column."""
    if value is None:
        if not field.null:
            raise ValueError
        return None
    if isinstance(field, models.TextField):
        if "\0" in (value := str(value)):
            raise ValueError
        return value
    if isinstance(field, models.FloatField):
        return float(value)
    if isinstance(field, models.DecimalField):
        value = Decimal(str(value))
        if value != round(value, field.decimal_places) or abs(value) >= 10 ** (field.max_digits - field.decimal_places):
            raise ValueError
        return value
    low, high = connection.ops.integer_field_range(field.get_internal_type())
    if not isinstance(value, int) or not low <= value <= high:
        raise ValueError
    return value


def differences(model, some):
    """The rows that are not the same as ours: (what happened to it, the row, {field: [what it was, what it is]})."""
    key, names = model.LAB_KEY, model.lab_fields()
    ours = {row[key]: row for row in
            model.objects.filter(**{f"{key}__in": [row[key] for row in some]}).values("gone_since", *names)}
    for row in some:
        old = ours.get(row[key])
        if old is None:
            yield Update.Kind.ADDED, row, {}
            continue
        values = {name: [old[name], row[name]] for name in names if old[name] != row[name]}
        if old["gone_since"]:
            yield Update.Kind.BACK, row, values
        elif values:
            yield Update.Kind.UPDATED, row, values


def save(load, model, different):
    """Add these rows or bring them up to date, and keep what they were."""
    rows = [model(**row) for _, row, _ in different]
    if model is Sample:
        taxa = dict(Taxon.objects.filter(taxonID__in={row.taxonID for row in rows}).values_list("taxonID", "id"))
        for row in rows:
            row.derive(taxa)
    model.objects.bulk_create(
        rows, update_conflicts=True, unique_fields=[model.LAB_KEY],
        update_fields=[field.name for field in model._meta.concrete_fields if field.name not in ("id", model.LAB_KEY)])
    Update.objects.bulk_create(
        Update(load=load, table=model.LAB_TABLE, number=row[model.LAB_KEY], kind=kind, values=values)
        for kind, row, values in different)


def mark_gone(load, model, numbers):
    model.objects.filter(**{f"{model.LAB_KEY}__in": numbers}).update(gone_since=timezone.now())
    Update.objects.bulk_create(
        (Update(load=load, table=model.LAB_TABLE, number=number, kind=Update.Kind.GONE) for number in numbers),
        batch_size=ROWS_AT_ONCE)
