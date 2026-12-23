"""Made-up samples, for the tests of this app and for the command made_up_samples. (Not named test_*.py: it holds no tests.)"""
import itertools
import sqlite3

from django.contrib.auth import get_user_model

from beetlesgallery.beetles_app.models import AreaGrant

from .models import LabTable, Sample, Taxon

_seq = itertools.count(1)


def make_name(name="Madeupus exemplum", **fields):
    """A name in the lab's species list."""
    n = next(_seq)
    fields.setdefault("taxonID", 900000 + n)
    return Taxon.objects.create(scientificName=name, **fields)


def make_sample(**fields):
    """A sample; public, unless uffeIsPublic=0 is given."""
    n = next(_seq)
    fields.setdefault("uffeID", 900000 + n)
    return Sample.objects.create(**fields)


def lab_file(tables, change=None):
    """
    A made-up copy of the lab's database, as the bytes of an SQLite file. `tables` is {the lab's name of a table: rows as
    {column: value}}; the other tables are there, but empty. `change` is a last bit of SQL.
    """
    columns = {model.LAB_TABLE: model.lab_fields() for model in LabTable.__subclasses__()}
    columns["users"] = ["id", "userID", "password", "userFullName", "userAffiliations", "userNotes", "email"]
    copy = sqlite3.connect(":memory:")
    for table, names in columns.items():
        copy.execute(f"CREATE TABLE {table} ({', '.join(names)})")
        for row in tables.get(table, ()):
            if table == "resources":
                row = {"uffeIsPublic": 1, "uffeDaysUntilPublic": 0} | row
            copy.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    if change:
        copy.executescript(change)
    copy.commit()
    return copy.serialize()


def person(name, *switches):
    """An account with these switches given to it."""
    user = get_user_model().objects.create_user(name, password="pw")
    AreaGrant.objects.bulk_create([AreaGrant(user=user, area=key) for key in switches])
    return user
