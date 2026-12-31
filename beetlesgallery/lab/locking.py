"""
Loading a copy of the lab's database makes all samples again, so whatever somebody updates while that goes on would be lost.
That is why the two never happen at the same time: there is one lock, which a load has alone, and which all people who update
something share. Reading goes on, and what takes many samples out reads all of them as they were at one moment.

It is a lock of our own, and not one on a table. Postgres takes those too, for a moment, when it tidies up a table by itself.
"""
from contextlib import contextmanager

from django.db import connection, transaction

LOCK_KEY = 0x6C616273   # any number that no other lock has (game_scoring.py)
SAVE_KEY = LOCK_KEY + 1
BUSY = "All samples are being updated at the moment. Please try again in a minute."


class Busy(Exception):
    """
    A copy of the lab's database is being checked or loaded, or all names are looked up again. For 30 000 samples that takes half a
    minute, and up to two when the computer has much else to do.
    """


def _lock(shared, wait, key=LOCK_KEY):
    """Until the end of the transaction."""
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT pg_{'' if wait else 'try_'}advisory_xact_lock{'_shared' if shared else ''}(%s)", [key])
        if not wait and not cursor.fetchone()[0]:
            raise Busy


def for_a_load(wait=True):
    """
    Inside the transaction of a load, or of whatever else goes through all of it: one at a time, and nobody updates a sample or
    a name until it is over.
    """
    _lock(shared=False, wait=wait)


@contextmanager
def updating(wait=False):
    """For whatever updates samples or names: one transaction. When a load is going on it stops with Busy, or waits for it."""
    with transaction.atomic():
        _lock(shared=True, wait=wait)
        yield


@contextmanager
def unlocked():
    """
    What was written down about samples can be changed or deleted in here: else the database refuses that (migration 0006). No page needs this.
    It is for who empties all tables of Samples or puts another copy of them in place, like staging_prepare and scripts/samples_from_copy.sh do.
    """
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL lab.unlocked = 'yes'")
        yield
        cursor.execute("SET LOCAL lab.unlocked = 'no'")


def one_at_a_time():
    """Inside `updating`: whoever saves something next waits until this transaction is over. It takes much less than a second."""
    _lock(shared=False, wait=True, key=SAVE_KEY)


@contextmanager
def one_moment():
    """For reading only: whatever is read here is from the same moment, even if a load ends in between."""
    outermost = not connection.in_atomic_block
    with transaction.atomic():
        if outermost:   # inside another transaction (a test) it is too late to say so
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        yield
