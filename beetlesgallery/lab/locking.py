"""
Loading a copy of the lab's database makes all samples again, so whatever somebody updates while that goes on would be lost.
That is why the two never happen at the same time. For both it is a lock on the table with the lab's rows; reading goes on.
"""
from contextlib import contextmanager

from django.db import OperationalError, connection, transaction

from .models import Row


class Busy(Exception):
    """A copy of the lab's database is being checked or loaded, or all names are looked up again. That takes less than half a minute."""


def _lock(how):
    with connection.cursor() as cursor:
        cursor.execute(f"LOCK TABLE {Row._meta.db_table} IN {how}")


def for_a_load():
    """
    Inside the transaction of a load, or of whatever else goes through all of it: one at a time, and nobody updates a sample or
    a name until it is over.
    """
    _lock("SHARE ROW EXCLUSIVE MODE")


@contextmanager
def updating(wait=False):
    """For whatever updates samples or names: one transaction. When a load is going on it stops with Busy, or waits for it."""
    with transaction.atomic():
        try:
            _lock("ROW EXCLUSIVE MODE" + ("" if wait else " NOWAIT"))
        except OperationalError as error:
            raise Busy from error
        yield
