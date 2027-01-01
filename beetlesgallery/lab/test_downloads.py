"""Who took samples out as a file (downloads.py), and the names that stay when an account is deleted (models.TheirName)."""
import re
from importlib import import_module
from pathlib import Path
from unittest import mock

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format

from beetlesgallery.beetles_app.areas import (
    BY_KEY, SAMPLES_AREAS, SAMPLES_BULK, SAMPLES_DOWNLOADS, SAMPLES_LOAD, SAMPLES_NAMES, SAMPLES_PRIVATE, TICKED)
from beetlesgallery.beetles_app.templatetags.beetle_tags import digit_groups
from beetlesgallery.beetles_app.testing import PageBehaviourCase

from . import downloads, editing, export_views, making, names, tasks
from .locking import unlocked
from .models import Download, HistoricalName, Load, Name, SwitchDay, TheirName, Update, Vial
from .testing import every_address, make_sample, person

User = get_user_model()
FILES = (   # each view that sends samples, what it is asked for, and its line: the kind, how many samples, how many of them private
    ("samples_table", "", "table", 3, 1), ("samples_table_made", "", "table", 3, 1), ("samples_darwin_core", "samples=public", "public", 2, 0),
    ("samples_darwin_core", "samples=all", "all", 3, 1), ("samples_old_site", "", "old site", 1, 1),
)


class WrittenDownTests(PageBehaviourCase):
    """Whoever takes samples out as a file gets a line in the record, before the file goes."""

    def setUp(self):
        super().setUp()
        self.loader = person("loader@example.org", SAMPLES_LOAD, SAMPLES_BULK)
        self.client.force_login(self.loader)
        for number, country, public in ((1, "Freedonia", True), (2, "Freedonia", False), (3, "Sylvania & Sons", True)):
            make_sample(id=number, vial=number, country=country, public=public)
        make_sample(id=4, vial=4, country="Freedonia", gone_since=timezone.now())

    def ask(self, name, query=""):
        return self.client.get(f"{reverse(name)}?{query}")

    def prepare(self):
        """So that there is something to tell the lab's old site, and a table that the worker has made."""
        editing.save_vial(Vial.objects.get(number=2).pk, {"county": ("", "Acorn")}, self.loader)
        request = RequestFactory().get("/")
        request.user = self.loader
        with mock.patch.object(tasks.make_table_task, "apply_async", lambda job, **_: making.make(*job)), override_settings(TAXONOMY_WARM_IN_BACKGROUND=True):
            self.assertTrue(making.later(request, 3))

    def test_every_file(self):
        self.prepare()
        for count, (name, query, kind, samples, private) in enumerate(FILES, 1):
            with self.subTest(name, query=query):
                before = timezone.now()
                self.assertIn("attachment", self.ask(name, query)["Content-Disposition"])
                line = Download.objects.latest("pk")
                self.assertEqual((Download.objects.count(), line.kind, line.samples, line.private, line.by, line.by_name, line.searched, line.address),
                                 (count, kind, samples, private, self.loader, "loader", "", ""))
                self.assertTrue(before <= line.made_at <= timezone.now())

    def test_a_new_file_needs_a_line_too(self):
        views = {pattern.name for pattern in every_address() if pattern.callback.__module__ == export_views.__name__}
        self.assertEqual(views, {name for name, *_ in FILES} | {"samples_empty_table"})   # that one has no samples in it
        sends = re.compile(r"FileResponse|StreamingHttpResponse|Content-Disposition|as_attachment")
        code = [file for file in Path(export_views.__file__).parent.rglob("*.py") if not file.name.startswith("test_")]
        self.assertEqual([file.name for file in code if sends.search(file.read_text(encoding="utf-8"))], ["export_views.py"])

    def test_without_the_line_there_is_no_file(self):
        self.prepare()
        self.client.raise_request_exception = False
        for name, query, *_ in FILES:
            with self.subTest(name, query=query), mock.patch.object(downloads, "write_down", side_effect=RuntimeError):
                answer = self.ask(name, query)
                self.assertEqual((answer.status_code, "Content-Disposition" in answer), (500, False))

    def test_what_they_searched_for(self):
        """In words, and as the address of the same list, whatever page of it they were on."""
        self.ask("samples_table", "q=sons&country=Sylvania+%26+Sons&sort=oldest&page=3")
        line = Download.objects.get()
        self.assertEqual((line.samples, line.searched, line.address),
                         (1, "Text: sons; Country: Sylvania & Sons", "q=sons&country=Sylvania+%26+Sons&sort=oldest"))
        self.assertEqual([one["sample"].pk for one in self.ask("samples", line.address).context["lines"]], [3])

    def test_a_filter_that_says_it_all_with_its_name(self):
        self.ask("samples_table", "mine=1&private=1")
        self.assertEqual(Download.objects.get().searched, "Public: Not public; Only what I entered or updated")

    def test_what_is_not_a_download(self):
        reader = person("reader", SAMPLES_PRIVATE)
        for user, name, query, status in (
                (self.loader, "samples_empty_table", "", 200), (self.loader, "samples_table", "from=nonsense", 302),
                (self.loader, "samples_darwin_core", "samples=private", 400), (reader, "samples_table", "", 403),
                (reader, "samples_darwin_core", "samples=public", 403), (reader, "samples_old_site", "", 403)):
            with self.subTest(name, query=query, user=user):
                self.client.force_login(user)
                self.assertEqual(self.ask(name, query).status_code, status)
        self.client.force_login(self.loader)
        self.assertEqual(self.ask("samples_old_site").status_code, 302)   # there is nothing to tell it
        self.assertFalse(Download.objects.exists())


class PageTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.watcher = person("watcher", SAMPLES_DOWNLOADS)
        self.page = reverse("samples_downloads")

    def lines(self, by, count=1, **said):
        now = timezone.now()
        return Download.objects.bulk_create(Download(**{"kind": "table", "samples": 1234, "private": 0, "by": by, "made_at": now} | said) for _ in range(count))

    def open(self, user, address=None, **query):
        self.client.force_login(user)
        return self.client.get(address or self.page, query)

    def test_who_sees_it(self):
        """Only the people that a superuser ticks for it: it comes with no other switch, and no other switch comes with it."""
        self.assertRedirectsToLogin(self.client.get(self.page))
        others = [person(f"with {key}", key) for key in SAMPLES_AREAS if key != SAMPLES_DOWNLOADS]
        self.assertEqual(len(others), 7)
        for user in (self.user, self.staff, *others):
            self.assertEqual(self.open(user).status_code, 403, user)
            self.assertNotContains(self.open(user, reverse("samples_data")), "open-downloads",
                                   status_code=200 if user.username in (f"with {SAMPLES_BULK}", f"with {SAMPLES_LOAD}") else 403)
        for user in (self.watcher, self.superuser):
            self.assertEqual(self.open(user).status_code, 200, user)
        self.assertEqual(self.client.post(self.page).status_code, 405)
        switch = BY_KEY[SAMPLES_DOWNLOADS]
        self.assertEqual((switch.default, switch.site_tool), (TICKED, True))   # not for every account, and not with an access request

    def test_somebody_who_sees_nothing_else_of_samples(self):
        self.assertContains(self.open(self.watcher, reverse("image_browser")), f'href="{reverse("samples_data")}"')   # in the menu
        for kind in Load.Kind.values:
            Load.objects.create(kind=kind, file_name="not for them", state=Load.State.CHECKED, by=self.superuser)
            Load.objects.create(kind=kind, file_name="not for them", state=Load.State.LOADED, by=self.superuser)
        data = self.open(self.watcher, reverse("samples_data"))
        self.assertNotContains(data, "not for them")
        self.assertContains(data, "See who downloaded samples.")
        self.assertEqual(set(re.findall(r'data-testid="(open-[\w-]+)"', data.content.decode())), {"open-downloads"})
        self.assertContains(data, f'href="{self.page}"')
        for name in ("samples", "samples_names", "samples_compare", "samples_table"):
            self.assertEqual(self.open(self.watcher, reverse(name)).status_code, 403, name)

    def test_what_a_line_says(self):
        ann = User.objects.create_user("ann@example.org")
        self.lines(ann, searched="Country: Sylvania & Sons", address="country=Sylvania+%26+Sons&sort=oldest", private=1000)
        self.lines(ann, kind="public")
        page = self.open(self.watcher)
        self.assertEqual([line.kind for line in page.context["page"]], ["public", "table"])   # the last one first
        self.assertContains(page, "Country: Sylvania &amp; Sons")
        self.assertContains(page, "Darwin Core Archive, public samples")
        self.assertNotContains(page, "example.org")
        for number in (1234, 1000):
            self.assertContains(page, digit_groups(number))
        there = f'href="{reverse("samples")}?country=Sylvania+%26+Sons&amp;sort=oldest"'
        self.assertNotContains(page, there)   # they may not open that list
        self.assertContains(self.open(self.superuser), there)

    def test_nobody_yet(self):
        self.assertContains(self.open(self.watcher), "Nobody has downloaded samples yet.")

    def test_pages_and_the_downloads_of_one_person(self):
        ann, bob = User.objects.create_user("ann"), User.objects.create_user("Bob")
        self.lines(ann, 51)
        self.assertNotContains(self.open(self.watcher), "<select")   # there is nobody else to choose
        self.lines(bob, 2)
        first = self.open(self.watcher)
        self.assertEqual((len(first.context["page"]), first.context["page"].paginator.count, first.context["people"]), (50, 53, ["ann", "Bob"]))
        self.assertEqual({line.by_name for line in self.open(self.watcher, page=2).context["page"]}, {"ann"})
        hers = self.open(self.watcher, who="ann", page=2)
        self.assertEqual((len(hers.context["page"]), hers.context["page"].paginator.count), (1, 51))
        self.assertContains(hers, "<option selected>ann</option>", html=True)
        self.assertContains(hers, "who=ann&amp;page=1")   # the other pages stay with her
        for nobody in ("carol", "a\0b", ""):
            self.assertEqual(self.open(self.watcher, who=nobody).context["page"].paginator.count, 53)

    def test_many_lines_ask_the_database_no_more_than_one(self):
        def asked():
            with CaptureQueriesContext(connection) as queries:
                self.open(self.superuser)
            return len(queries)
        for name in ("ann", "bob"):
            self.lines(User.objects.create_user(name))
        self.open(self.superuser)
        few = asked()
        self.lines(User.objects.get(username="ann"), 40, searched="Country: Freedonia")
        self.assertEqual(asked(), few)


class NamesThatStayTests(TestCase):
    """An account goes when somebody asks for that. What it did to samples keeps its name (owner, 30 Dec 2026)."""

    def test_each_table_with_an_account_has_the_name_beside_it(self):
        for model in apps.get_app_config("lab").get_models():
            with self.subTest(model.__name__):
                fields = model._meta.concrete_fields
                accounts = {field.name for field in fields if field.related_model is User}
                self.assertEqual({field.person for field in fields if isinstance(field, TheirName)}, accounts)
                if model is not HistoricalName:   # only simple_history writes that one
                    guarded = [constraint.condition for constraint in model._meta.constraints if constraint.name.endswith("_has_their_name")]
                    self.assertEqual(guarded, [Q(**{account: None}) | ~Q(**{f"{account}_name": ""}) for account in accounts])

    def test_the_account_goes_and_the_name_stays(self):
        gone, stays = User.objects.create_user("gone@example.org"), User.objects.create_user("stays")
        make_sample(id=1, vial=1)
        editing.save_vial(Vial.objects.get().pk, {"county": ("", "Acorn")}, gone)
        editing.remove(1, "Lost", stays)
        Load.objects.create(file_name="samples.csv", by=gone)
        Download.objects.create(kind="table", samples=1, private=1, by=gone)
        SwitchDay.objects.create(by=gone)
        name = Name.objects.create(name="Fictus minor")
        names.decide(name.pk, None, gone, name.stamp)
        gone.delete()
        self.assertEqual([(update.by, update.by_name) for update in Update.objects.order_by("pk")], [(None, "gone"), (stays, "stays")])
        for model in (Load, Download, SwitchDay):
            self.assertEqual((model.objects.get().by, model.objects.get().by_name), (None, "gone"), model)
        self.assertEqual((Name.objects.get().decided_by, Name.objects.get().decided_by_name), (None, "gone"))
        self.assertEqual(HistoricalName.objects.latest("pk").decided_by_name, "gone")

    def test_the_last_one_to_do_something_has_their_name_there(self):
        ann, bob = User.objects.create_user("ann"), User.objects.create_user("bob")
        name = Name.objects.create(name="Fictus minor")
        for who in (ann, bob):
            names.decide(name.pk, None, who, Name.objects.get().stamp)
            self.assertEqual(Name.objects.get().decided_by_name, who.username)
        names.undo(name.pk, Name.objects.get().stamp)
        self.assertEqual((Name.objects.get().decided_by, Name.objects.get().decided_by_name), (None, ""))
        load = Load.objects.create(file_name="samples.csv", state=Load.State.CHECKED, by=ann)
        Load.move(load.pk, [Load.State.CHECKED], Load.State.LOADING, by=bob)
        load.refresh_from_db()
        self.assertEqual((load.by, load.by_name), (bob, "bob"))

    def test_a_name_that_changes_later_stays_what_it_was(self):
        ann = User.objects.create_user("ann")
        Download.objects.create(kind="table", samples=1, private=1, by=ann)
        ann.username = "anna"
        ann.save()
        self.assertEqual(Download.objects.get().by_name, "ann")

    def test_the_database_takes_no_account_without_its_name(self):
        ann = User.objects.create_user("ann")
        for model, about, account in ((Update, {"table": "vial", "number": 1, "kind": "updated"}, "by"), (Load, {"file_name": "samples.csv"}, "by"),
                                      (Download, {"kind": "table", "samples": 1, "private": 1}, "by"), (SwitchDay, {}, "by"), (Name, {"name": "Fictus"}, "decided_by")):
            row = model.objects.create(**about)
            with self.subTest(model.__name__), self.assertRaises(IntegrityError), transaction.atomic():
                model.objects.filter(pk=row.pk).update(**{account: ann})

    def test_the_names_of_what_is_there_already(self):
        """What the migration does with the rows of before."""
        ann = User.objects.create_user("ann@example.org")
        rules = [(model, rule) for model in (Update, Load, SwitchDay, Name) for rule in model._meta.constraints if rule.name.endswith("_has_their_name")]
        with connection.schema_editor() as editor:   # all of this is undone at the end of the test
            for model, rule in rules:
                editor.remove_constraint(model, rule)
        for by in (ann, None):
            Update.objects.create(table="vial", number=1, kind="updated", by=by)
            Load.objects.create(file_name="samples.csv", by=by)
        SwitchDay.objects.create(by=ann)
        Name.objects.create(name="Fictus minor", decided_by=ann)
        with unlocked():
            HistoricalName.objects.update(history_user=ann)
        rows = [(Update, "by"), (Load, "by"), (SwitchDay, "by"), (Name, "decided_by"), (HistoricalName, "decided_by"), (HistoricalName, "history_user")]
        for model, account in rows:
            with unlocked():
                model.objects.update(**{f"{account}_name": ""})
        migration = import_module("beetlesgallery.lab.migrations.0005_downloads_and_names_that_stay")
        self.assertEqual({(model.__name__, account) for model, account in rows}, {*migration.WHO})
        with unlocked():   # the lock came after this migration
            migration.write_names(apps, None)
        for model, account in rows:
            with self.subTest(model.__name__, account=account):
                self.assertEqual({*model.objects.values_list(account, f"{account}_name")} - {(None, "")}, {(ann.pk, "ann")})


class OnThePagesTests(PageBehaviourCase):
    def test_the_pages_still_say_who_it_was(self):
        gone, today = User.objects.create_user("gone@example.org"), date_format(timezone.localdate(), "j M Y")
        for number in (1, 2):
            make_sample(id=number, vial=12)
        editing.save_vial(Vial.objects.get().pk, {"county": ("", "Acorn")}, gone)
        editing.remove(2, "Lost", gone)
        editing.start(gone)
        name = Name.objects.create(name="Fictus minor")
        names.decide(name.pk, None, gone, name.stamp)
        for kind in Load.Kind.values:
            Load.objects.create(kind=kind, file_name=f"{kind}.csv", state=Load.State.LOADED, by=gone)
        gone.delete()
        self.client.force_login(self.superuser)
        vial, data = self.client.get(reverse("samples_vial", args=[12])), self.client.get(reverse("samples_data"))
        self.assertContains(vial, f"Removed on {today} by gone: Lost")
        self.assertRegex(vial.content.decode(), r"\d\d:\d\d, gone: Updated")
        self.assertContains(data, f"Samples are entered here since {today} (gone).")
        self.assertContains(data, f"gone, {today}", len(Load.Kind.values))
        self.assertContains(self.client.get(reverse("samples_names"), {"show": "decided"}), f"gone, {today}")

    def test_no_name_where_nobody_did_it(self):
        """What came with a copy of the lab's database, or from before we wrote down who."""
        make_sample(id=1, vial=12, gone_since=timezone.now())
        SwitchDay.objects.create()
        self.client.force_login(self.superuser)
        today = date_format(timezone.localdate(), "j M Y")
        self.assertContains(self.client.get(reverse("samples_vial", args=[12])), f"Removed on {today}</p>")
        self.assertContains(self.client.get(reverse("samples_data")), f"Samples are entered here since {today}.</p>")


class WhoTookItBackTests(PageBehaviourCase):
    def test_who_took_a_decision_back(self):
        """Then the name itself says nothing about a person any more. The history of it does."""
        ann = person("ann", SAMPLES_NAMES)
        name = Name.objects.create(name="Fictus minor")
        names.decide(name.pk, None, self.superuser, name.stamp)
        self.client.force_login(ann)
        self.client.post(reverse("samples_name", args=[name.pk]), {"stamp": Name.objects.get().stamp, "undo": "1"})
        ann.delete()
        last = HistoricalName.objects.latest("pk")
        self.assertEqual((last.decided_by_name, last.history_user, last.history_user_name), ("", None, "ann"))
