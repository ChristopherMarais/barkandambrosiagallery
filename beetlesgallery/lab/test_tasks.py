"""The background work of a load (tasks.py): after it, no empty room stays behind in the tables."""
from unittest import mock

from django.db import OperationalError, connection
from django.test import TestCase

from . import tasks
from .models import Load, Sample
from .test_loading import LoadingCase


class TidyUpTests(TestCase):
    """A test is a transaction, where tidying up is not possible. So it goes over another connection here, like in the worker."""

    def setUp(self):
        self.worker = connection.copy()
        self.addCleanup(self.worker.close)
        self.enterContext(mock.patch.object(tasks, "connection", self.worker))

    def files(self):
        """{a table: the file that it is in}. A table that is made small is in another one afterwards."""
        with connection.cursor() as cursor:
            cursor.execute("SELECT relname, pg_relation_filenode(oid) FROM pg_class WHERE relkind = 'r' AND relname LIKE 'lab\\_%%'", [])
            return dict(cursor.fetchall())

    def setting(self):
        with self.worker.cursor() as cursor:
            cursor.execute("SHOW lock_timeout")
            return cursor.fetchone()[0]

    def test_every_table(self):
        before = self.files()
        self.assertIn("lab_sample", before)
        tasks.tidy_up("VACUUM (ANALYZE)")
        self.assertEqual(self.files(), before)   # the room can be used again, but it is still there
        tasks.tidy_up("VACUUM (FULL, ANALYZE)")
        after = self.files()
        self.assertEqual([table for table in before if after[table] == before[table]], [])
        self.assertEqual(self.setting(), "0")    # so other work of the worker waits as long as it has to

    def test_a_table_that_somebody_reads_is_left_as_it_is(self):
        """
        Everybody who opens a page would have to wait. AT_MOST stays as it is here: Postgres may be tidying up another table at the
        same moment, and gives way after a second. With a shorter wait that table would be left as it is too, once in a while.
        """
        Sample.objects.exists()   # until this test is over, we are somebody who reads it
        before = self.files()
        with self.assertLogs(tasks.logger, "WARNING") as said:
            tasks.tidy_up("VACUUM (FULL, ANALYZE)")
        self.assertEqual([record.getMessage() for record in said.records],
                         ["lab_sample was not tidied up after a load: somebody was reading it"])
        after = self.files()
        self.assertEqual([table for table in before if after[table] == before[table]], ["lab_sample"])
        self.assertEqual(self.setting(), "0")

    def test_another_error_is_not_hidden(self):
        with self.assertRaises(OperationalError), mock.patch.object(tasks, "AT_MOST", "50ms"):
            with self.worker.cursor() as cursor:
                cursor.execute("SET statement_timeout = '1ms'")
            Sample.objects.exists()
            tasks.tidy_up("VACUUM (FULL, ANALYZE)")


class TaskTests(LoadingCase):
    def test_a_check_and_a_load(self):
        load = self.receive({"resources": [{"uffeID": 1}]})
        with mock.patch.object(tasks, "tidy_up", wraps=tasks.tidy_up) as tidied:   # nothing of it stops a test
            tasks.check_load_task(load.pk)
            Load.move(load.pk, [Load.State.CHECKED], Load.State.LOADING)
            tasks.bring_in_task(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, load.problem), (Load.State.LOADED, ""))
        self.assertEqual([call.args for call in tidied.call_args_list], [("VACUUM (ANALYZE)",), ("VACUUM (FULL, ANALYZE)",)])
