"""A copy of the lab's database is loaded, or people update something, but never both at once (locking.py)."""
from unittest import mock

from django.db import OperationalError, connection
from django.test import TestCase

from . import editing, locking
from .models import Project


class SomebodyElse:
    """Somebody with a connection of their own, who does something at the same time."""

    def __init__(self, test):
        self.connection = connection.copy()
        test.addCleanup(self.connection.close)
        for one in (connection, self.connection):   # in one test, the two could wait for each other forever
            with one.cursor() as cursor:
                cursor.execute("SET lock_timeout = '500ms'")
        self.connection.set_autocommit(False)

    def locks(self, shared, wait=False):
        with mock.patch.object(locking, "connection", self.connection):
            locking._lock(shared, wait)

    def is_done(self):
        self.connection.rollback()


class LockingTests(TestCase):
    def setUp(self):
        self.somebody = SomebodyElse(self)

    def test_during_a_load(self):
        self.somebody.locks(shared=False)
        with self.assertRaises(locking.Busy):
            locking.for_a_load(wait=False)
        with self.assertRaises(locking.Busy), locking.updating():
            self.fail("It is not over yet.")
        self.somebody.is_done()
        with locking.updating():
            pass

    def test_while_somebody_updates_something(self):
        self.somebody.locks(shared=True)
        with locking.updating():
            pass
        with self.assertRaises(locking.Busy):
            locking.for_a_load(wait=False)
        self.somebody.is_done()
        locking.for_a_load(wait=False)

    def test_a_load_waits_for_the_people_who_were_first(self):
        with locking.updating(), self.assertRaisesMessage(OperationalError, "lock timeout"):
            self.somebody.locks(shared=False, wait=True)

    def test_what_nobody_can_do_again_waits_for_a_load(self):
        self.somebody.locks(shared=False)
        with self.assertRaisesMessage(OperationalError, "lock timeout"), locking.updating(wait=True):
            self.fail("It is not over yet.")

    def test_all_or_nothing(self):
        """An update is one transaction. Without one the lock would be gone before the update begins."""
        with self.assertRaises(ZeroDivisionError), locking.updating():
            Project.objects.create(name="Only half of it")
            1 / 0
        self.assertFalse(Project.objects.exists())

    def test_postgres_tidies_up_a_table(self):
        """It does that by itself, once in a while, and locks the table. That is no reason to tell somebody to try again."""
        for how in ("SHARE UPDATE EXCLUSIVE", "ACCESS EXCLUSIVE"):   # to tidy up, and to give back what is empty at the end
            with self.subTest(how=how), self.somebody.connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '30s'")   # it can be doing that right now, and stops a second after somebody asks for the table
                cursor.execute(f"LOCK TABLE lab_packedrows IN {how} MODE")
                with locking.updating():
                    pass
                editing.start()
                self.assertTrue(editing.go_back())
