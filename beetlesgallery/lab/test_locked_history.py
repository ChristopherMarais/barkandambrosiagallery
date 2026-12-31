"""What was written down about samples stays as it is: the database itself refuses to change or delete it (migration 0006, docs/samples.md)."""
import uuid
from datetime import UTC, datetime
from importlib import import_module

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, models, transaction
from django.test import TestCase

from . import editing, names, undoing
from .locking import unlocked
from .models import Download, HistoricalName, Load, Name, SwitchDay, TheirName, Update
from .test_add_tables import AddCase
from .test_edit_tables import MINOR
from .testing import make_sample

User = get_user_model()
migration = import_module("beetlesgallery.lab.migrations.0006_locked_history")
OTHER = {   # another value for each kind of field
    models.JSONField: '{"country": ["Norway", "Sweden"]}', models.DateTimeField: datetime(2020, 1, 1, tzinfo=UTC), models.UUIDField: uuid.uuid4(),
    models.BinaryField: b"other"}


class LockedCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.ann, cls.bob = User.objects.create_user("ann"), User.objects.create_user("bob")
        make_sample(id=1, vial=1)
        make_sample(id=2, vial=2)
        cls.load = Load.objects.create(file_name="samples.csv", kind=Load.Kind.NEW, state=Load.State.LOADED, by=cls.ann)
        cls.update = Update.objects.create(table=Update.VIAL, number=1, kind="updated", values={"country": ["", "Norway"]}, why="why", load=cls.load,
                                           by=cls.ann, once=uuid.uuid4())
        cls.download = Download.objects.create(kind="table", samples=2, private=1, by=cls.ann)
        names.decide(Name.objects.create(name="Fictus minor").pk, None, cls.ann, "")
        cls.decision = HistoricalName.objects.latest("pk")
        with unlocked():
            HistoricalName.objects.filter(pk=cls.decision.pk).update(history_user=cls.ann, history_user_name="ann")
        cls.rows = (cls.update, cls.download, cls.decision, cls.load)

    def assertRefused(self, sql, *values, what=""):
        said = f"What was written down about samples stays as it is{what}"
        with self.assertRaisesMessage(IntegrityError, said), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, values)

    def other(self, field, now):
        """What the field does not say now."""
        if field.is_relation:
            return self.bob.pk if field.related_model is User else now + 1 if field.related_model is Load else "another species"
        for kind, value in OTHER.items():
            if isinstance(field, kind):
                return value
        return now + 1000 if isinstance(now, int) else "another"[:field.max_length]


class LockedTests(LockedCase):
    def test_no_column_can_change_but_for_what_a_row_is_about(self):
        """Every column that there is, so also one that is added later. The account can go, but nobody else can take its place."""
        for row in self.rows:
            table = row._meta.db_table
            may_change, may_go, _ = migration.LOCKED[table]
            for field in row._meta.concrete_fields:
                column, now = field.column, getattr(row, field.attname)
                with self.subTest(table, column=column):
                    if column in may_change:
                        with transaction.atomic(), connection.cursor() as cursor:
                            cursor.execute(f'update {table} set "{column}" = "{column}"')
                    else:
                        self.assertRefused(f'update {table} set "{column}" = %s where {row._meta.pk.column} = {row.pk}', self.other(field, now))
                    if column in may_go:
                        with transaction.atomic(), connection.cursor() as cursor:
                            cursor.execute(f'update {table} set "{column}" = null where {row._meta.pk.column} = {row.pk}')
        self.assertEqual({table: set(allowed[0]) | set(allowed[1]) for table, allowed in migration.LOCKED.items()}, {
            "lab_update": {"table", "number", "by_id", "once"}, "lab_download": {"by_id"}, "lab_historicalname": {"history_user_id"},
            "lab_load": {"state", "state_since", "report", "by_id"}})

    def test_no_row_can_go(self):
        connection.check_constraints()   # what the rows of this test still wait for
        for row in self.rows:
            table = row._meta.db_table
            with self.subTest(table):
                self.assertRefused(f"delete from {table}", what=f" (DELETE of {table})")
                self.assertRefused(f"truncate {table} cascade", what=f" (TRUNCATE of {table})")   # and not because of another one that goes along
                with self.assertRaises(IntegrityError), transaction.atomic():
                    type(row).objects.filter(pk=row.pk).delete()

    def test_new_rows_are_as_welcome_as_before(self):
        for row in (self.update, self.download, self.decision, self.load):
            before = type(row).objects.count()
            row.pk, row._state.adding = None, True
            if row is self.update:
                row.once = None
            row.save()
            self.assertEqual(type(row).objects.count(), before + 1)

    def test_a_file_on_its_way_moves_on_until_it_is_saved(self):
        load = Load.objects.create(file_name="samples.csv", state=Load.State.CHECKING, by=self.ann)
        for after, about in ((Load.State.CHECKED, {"report": {"rows": 1}, "content": b"rows"}), (Load.State.LOADING, {"by": self.bob, "answers": {"a": "b"}}),
                             (Load.State.LOADED, {"report": {"rows": 2}}), (Load.State.UNDONE, {"report": {"undone": {}}})):
            self.assertTrue(Load.move(load.pk, Load.State.values, after, **about), after)
        load.refresh_from_db()
        self.assertEqual((load.by_name, bytes(load.content), load.report), ("bob", b"", {"undone": {}}))
        self.assertRefused("update lab_load set by_name = 'ann' where id = %s", load.pk)

    def test_every_table_with_a_name_is_locked_or_has_a_history_that_is(self):
        named = {model._meta.db_table for model in apps.get_app_config("lab").get_models() if any(isinstance(field, TheirName) for field in model._meta.fields)}
        self.assertEqual(named - migration.LOCKED.keys(), {Name._meta.db_table, SwitchDay._meta.db_table})
        self.assertEqual(Name.history.model, HistoricalName)

    def test_somebody_with_the_key(self):
        """Until the end of the block, also when something goes wrong in it."""
        with unlocked():
            Update.objects.update(why="another")
        self.assertEqual(Update.objects.get().why, "another")
        self.assertRefused("update lab_update set why = 'a third'")
        with self.assertRaises(ZeroDivisionError), unlocked():
            Update.objects.update(why=str(1 / 0))
        self.assertRefused("update lab_update set why = 'a third'")
        with unlocked():
            for row in self.rows:
                type(row).objects.filter(pk=row.pk).delete()
        self.assertFalse(Update.objects.exists())

    def test_it_can_be_taken_off_and_put_on_again(self):
        """The migration, back and forth."""
        [lock] = migration.Migration.operations
        with connection.cursor() as cursor:
            cursor.execute("set constraints all immediate")
            for line in lock.reverse_sql:
                cursor.execute(line)
        Update.objects.update(why="another")
        with connection.cursor() as cursor:
            for line in lock.sql:
                cursor.execute(line)
        self.assertRefused("update lab_update set why = 'a third'")
        with connection.cursor() as cursor:
            cursor.execute("select count(*) from pg_trigger where tgname like 'lab\\_%%' and not tgisinternal")
            self.assertEqual(cursor.fetchone(), (3 * len(migration.LOCKED),))


class UndoneTests(AddCase):
    """A table with new samples that somebody undoes takes them out of the database. Who added them, and who took them out, stays written down."""

    def written_about(self, sample, before=""):
        """Its updates and those of its vial: [(the kind, who, why)] for each."""
        return [[*Update.objects.filter(table=before + table, number=number).order_by("pk").values_list("kind", "by_name", "why")]
                for table, number in ((Update.VIAL, sample.vial_id), (Update.BEETLE, sample.pk))]

    def test_who_added_them_and_who_took_them_out(self):
        load = self.save(self.table(f",{MINOR},1,,,,,", f",{MINOR},2,,,,,"))
        gone, stays = self.new(load)
        editing.save_beetle(stays.pk, {"sex": ("", "1 f")}, self.other)
        undoing.undo(load.pk, self.other)
        self.assertEqual(self.written_about(gone, Update.TAKEN_OUT), [[("added", "editor", "Table: samples.csv"), ("gone", "other", "Undone: samples.csv")]] * 2)
        self.assertEqual(self.written_about(gone), [[], []])
        self.assertEqual(self.written_about(stays), [[("added", "editor", "Table: samples.csv")], [("added", "editor", "Table: samples.csv"), ("updated", "other", "")]])
        self.assertEqual(Update.objects.exclude(once=None).count(), 1)   # the rows that went can come again, with the same keys

    def test_another_one_with_the_same_id_has_nothing_to_do_with_it(self):
        self.assertTrue(editing.go_back())
        editing.start(self.by)   # from here on the ids go on from what is there
        load = self.save(self.table(f",{MINOR},1,,,,,"))
        [gone] = self.new(load)
        undoing.undo(load.pk, self.by)
        self.assertTrue(editing.go_back())
        editing.start(self.by)
        new = editing.new_vial()
        editing.add(new, {}, self.other)
        self.assertEqual(new.pk, gone.pk)
        self.assertEqual(self.written_about(new), [[("added", "other", "")]] * 2)
