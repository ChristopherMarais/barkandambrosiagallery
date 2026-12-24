"""
Loading a copy of the lab's database makes all samples again, so whatever somebody updates while that goes on would be lost.
That is why the two never happen at the same time. For both it is a lock on the table with the lab's rows; reading goes on, and
what takes many samples out reads all of them as they were at one moment.
"""
from contextlib import contextmanager

from django.db import OperationalError, connection, transaction

from .models import Row


BUSY = "All samples are being updated at the moment. Please try again in half a minute."


class Busy(Exception):
    """A copy of the lab's database is being checked or loaded, or all names are looked up again. That takes less than half a minute."""


def _lock(how, wait):
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"LOCK TABLE {Row._meta.db_table} IN {how} MODE{'' if wait else ' NOWAIT'}")
    except OperationalError as error:
        raise Busy from error


def for_a_load(wait=True):
    """
    Inside the transaction of a load, or of whatever else goes through all of it: one at a time, and nobody updates a sample or
    a name until it is over.
    """
    _lock("SHARE ROW EXCLUSIVE", wait)


@contextmanager
def updating(wait=False):
    """For whatever updates samples or names: one transaction. When a load is going on it stops with Busy, or waits for it."""
    with transaction.atomic():
        _lock("ROW EXCLUSIVE", wait)
        yield


@contextmanager
def one_moment():
    """For reading only: whatever is read here is from the same moment, even if a load ends in between."""
    outermost = not connection.in_atomic_block
    with transaction.atomic():
        if outermost:   # inside another transaction (a test) it is too late to say so
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        yield
