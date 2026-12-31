"""The table for Excel of a long list: the background worker makes it, and a line on the page says how far it is (making.py)."""
import re
import time
from datetime import UTC, datetime, timedelta
from html import unescape
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.cache.backends.dummy import DummyCache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app.areas import SAMPLES_DOWNLOAD, SAMPLES_LOAD, SAMPLES_PRIVATE
from beetlesgallery.beetles_app.middleware import TIMEZONE_COOKIE
from beetlesgallery.beetles_app.models import AreaGrant
from beetlesgallery.beetles_app.testing import PageBehaviourCase

from . import making
from .models import Download, Vial
from .tasks import make_table_task
from .test_table import first_sheet, rows_in
from .testing import make_sample, person

MAKING = "Making your table of 3 samples. You can go on working."
WAITING = "Your table of 3 samples waits until another job is done. You can go on working."
READY = "Your table is ready. Download"
FAILED = "Your table could not be made. Please try again. Try again"


def in_a_while(**long):
    """What is done in here is done so much later."""
    return mock.patch.object(timezone, "now", return_value=timezone.now() + timedelta(**long))


class WorkerCase(PageBehaviourCase):
    """Three samples are many here, and the worker works when the test says so."""

    def setUp(self):
        super().setUp()
        for number, public in ((1, True), (2, False), (3, True)):
            make_sample(id=number, vial=number, country="Freedonia", public=public)
        make_sample(id=4, vial=4, country="Sylvania & Sons")
        self.jobs = []
        for change in (override_settings(TAXONOMY_WARM_IN_BACKGROUND=True), mock.patch.object(making, "AT_ONCE", 2),
                       mock.patch.object(make_table_task, "apply_async", lambda job, **_: self.jobs.append(job))):
            self.enterContext(change)
        self.reader = person("reader", SAMPLES_DOWNLOAD)
        self.client.force_login(self.reader)

    def ask(self, address="", **headers):
        return self.client.get(f"{reverse('samples_table')}?{address}", headers=headers)

    def work(self):
        timezone.deactivate()   # the worker does not know where people are
        while self.jobs:
            make_table_task(*self.jobs.pop(0))

    def says(self, name="samples"):
        """What the line on this page says. None when it is not there."""
        said = re.search(r'data-testid="table-line">(.*?)</div>\s*<script>', self.client.get(reverse(name)).content.decode(), re.DOTALL)
        return said and " ".join(unescape(re.sub(r"<[^>]*>", " ", said[1])).split())

    def state(self):
        return self.client.get(reverse("samples_table_line")).json()["state"]

    def take(self):
        return self.client.get(reverse("samples_table_made"))

    def numbers(self, answer):
        return [row["catalogNumber"] for row in rows_in(b"".join(answer.streaming_content))]

    def kept(self):
        """What there is in the cache about tables, by its key."""
        return sorted(key.rpartition("lab_table:")[2] for key in cache._cache if "lab_table" in key)

    def assertNotThere(self, answer):
        self.assertRedirects(answer, reverse("samples"), fetch_redirect_response=False)
        self.assertContains(self.client.get(answer["Location"]), "This table is not kept any more. Please download it again.")


class TheFileTests(WorkerCase):
    def test_it_is_the_same_as_at_once(self):
        for number in (5, 6, 7):
            make_sample(id=number, country="Freedonia", gone_since=datetime(2026, 5, 6, 20, tzinfo=UTC))
        self.client.cookies[TIMEZONE_COOKIE] = "Asia/Bangkok"   # it is the next day there
        for address, numbers in (("", [4, 3, 2, 1]), ("country=Freedonia&sort=oldest&page=7", [1, 2, 3]), ("removed=1", [7, 6, 5])):
            with self.subTest(address), mock.patch.object(making, "moment", return_value=datetime(2026, 12, 28, 14, 3, tzinfo=UTC)):
                self.ask(address)
                self.work()
                made = self.take()
                with mock.patch.object(making, "AT_ONCE", 100):
                    at_once = self.ask(address)
                for header in ("Content-Type", "Content-Disposition", "Cache-Control"):
                    self.assertEqual(made[header], at_once[header])
                made, at_once = (b"".join(answer.streaming_content) for answer in (made, at_once))
                self.assertEqual(first_sheet(made), first_sheet(at_once))
                self.assertEqual([row["catalogNumber"] for row in rows_in(made)], numbers)
        self.assertEqual({row["removedOn"] for row in rows_in(made)}, {"2026-05-07"})

    def test_a_short_list_comes_at_once(self):
        self.assertEqual(self.numbers(self.ask("country=Sylvania+%26+Sons")), [4])
        self.assertEqual((self.jobs, self.kept()), ([], []))

    def test_what_is_written_down(self):
        """When it goes to the person, each time, with what was true when it was made."""
        self.ask("country=Freedonia&sort=oldest&page=2")
        self.work()
        self.assertFalse(Download.objects.exists())
        make_sample(id=5, vial=5, country="Freedonia")
        Vial.objects.update(public_from=None)
        for times in (1, 2):
            before = timezone.now()
            self.assertEqual(self.numbers(self.take()), [1, 2, 3])
            line = Download.objects.latest("pk")
            self.assertEqual((Download.objects.count(), line.by, line.kind, line.samples, line.private, line.searched, line.address),
                             (times, self.reader, "table", 3, 1, "Country: Freedonia", "country=Freedonia&sort=oldest"))
            self.assertGreaterEqual(line.made_at, before)


class WhoGetsItTests(WorkerCase):
    def test_it_belongs_to_one_person(self):
        self.ask()
        self.work()
        self.client.force_login(person("other", SAMPLES_DOWNLOAD))
        self.assertIsNone(self.says())
        self.assertNotThere(self.take())
        self.assertFalse(Download.objects.exists())
        self.ask("country=Freedonia")
        self.work()
        self.assertEqual(self.numbers(self.take()), [3, 2, 1])
        self.client.force_login(self.reader)
        self.assertEqual(self.numbers(self.take()), [4, 3, 2, 1])

    def may(self, area, allowed):
        AreaGrant.objects.update_or_create(user=self.reader, area=area, defaults={"allowed": allowed})

    def test_who_may_not_have_it_any_more(self):
        """Whether the right goes before the table is made or after it. Then it is thrown away, and does not come back with the right."""
        for area in (SAMPLES_DOWNLOAD, SAMPLES_PRIVATE):
            for made in (True, False):
                with self.subTest(area, made=made):
                    self.ask()
                    if made:
                        self.work()
                    self.may(area, False)
                    self.work()
                    self.assertEqual(self.client.get(reverse("samples_table_line")).status_code, 403)
                    self.assertEqual(self.take().status_code, 403)
                    self.assertEqual(self.kept(), [])
                    self.may(area, True)
                    self.assertIsNone(self.says())
                    self.assertNotThere(self.take())
        self.assertFalse(Download.objects.exists())

    def test_who_is_not_here_any_more(self):
        for change in (lambda user: user.update(is_active=False), lambda user: user.delete()):
            user = person("leaves", SAMPLES_DOWNLOAD)
            self.client.force_login(user)
            self.ask()
            change(get_user_model().objects.filter(pk=user.pk))
            self.work()
            self.assertNotIn(f"file:{user.pk}", self.kept())
            get_user_model().objects.filter(username="leaves").delete()

    def test_nobody_else_can_learn_of_it(self):
        """What people searched for is private too. The job and the names in the cache say no more than whose table it is."""
        self.ask("country=Freedonia")
        (whose, which), = self.jobs
        self.assertEqual(whose, self.reader.pk)
        self.assertRegex(which, r"^\w{12}$")
        self.work()
        self.assertEqual(self.kept(), [f"{part}:{whose}" for part in ("asked", "file", "made")])
        self.client.logout()
        for name in ("samples_table_line", "samples_table_made"):
            self.assertRedirectsToLogin(self.client.get(reverse(name)))

    def test_for_a_day(self):
        """And for ten minutes after they took it, for who clicks once more."""
        def after(minutes):
            return mock.patch("time.time", return_value=time.time() + minutes * 60)
        self.ask()
        self.work()
        with after(23 * 60):
            self.assertEqual(self.state(), "ready")
        with after(25 * 60):
            self.assertIsNone(self.state())
            self.assertNotThere(self.take())
        self.ask()
        self.work()
        self.take()
        with after(9):
            self.assertEqual(self.take().status_code, 200)
        with after(20):
            self.assertNotThere(self.take())


class LineTests(WorkerCase):
    def test_from_asking_until_they_have_it(self):
        def look(*about):
            with in_a_while(minutes=1):
                self.assertEqual(self.says(), MAKING)
            return table_of(*about)
        table_of = making.table_of
        self.assertIsNone(self.says())
        self.assertRedirects(self.ask("country=Freedonia&sort=oldest"), f"{reverse('samples')}?country=Freedonia&sort=oldest")
        self.assertEqual(self.says(), MAKING)   # nobody has begun yet, but that is a matter of seconds
        with in_a_while(seconds=5):
            self.assertEqual(self.says(), WAITING)
        with mock.patch.object(making, "table_of", look):
            self.work()
        self.assertEqual(self.says(), READY)
        self.assertContains(self.client.get(reverse("samples")), f'href="{reverse("samples_table_made")}"')
        self.take()
        self.assertIsNone(self.says())
        self.assertIsNone(self.state())

    def test_what_the_page_asks_for_later_says_the_same(self):
        self.ask()
        for state in ("making", "ready"):
            now = self.client.get(reverse("samples_table_line")).json()
            self.assertEqual(now["state"], state)
            self.assertContains(self.client.get(reverse("samples")), f'data-testid="table-line">{now["line"]}</div>')
            self.work()

    def test_it_gets_ready_between_two_pages(self):
        """A page downloads it by itself when it hears of "ready" after something else. One that opens just then still does, one that opens later not."""
        def takes_it_for():
            return re.search(r'data-state="(\w+)" data-testid="table-line">', self.client.get(reverse("samples")).content.decode())[1]
        self.ask()
        self.assertEqual(takes_it_for(), "making")
        self.work()
        for seconds, taken_for in ((0, "making"), (10, "making"), (20, "ready")):
            with self.subTest(seconds), in_a_while(seconds=seconds):
                self.assertEqual((self.says(), takes_it_for()), (READY, taken_for))

    def test_it_is_on_samples_and_on_data(self):
        self.client.force_login(person("loader", SAMPLES_LOAD))
        self.assertEqual([self.says(page) for page in ("samples", "samples_data")], [None, None])
        self.ask("country=Freedonia")
        self.assertEqual([self.says(page) for page in ("samples", "samples_data")], [MAKING, MAKING])

    def test_back_to_the_page_they_came_from(self):
        there = "http://testserver" + reverse("samples")
        for came_from, back in ((f"{there}?country=Freedonia&page=2", None), ("http://testserver" + reverse("samples_data"), None),
                                ("http://testserver" + reverse("samples_vial", args=[1]), "?country=Freedonia"),
                                ("https://example.org" + reverse("samples"), "?country=Freedonia"), ("", "?country=Freedonia")):
            with self.subTest(came_from):
                answer = self.ask("country=Freedonia", referer=came_from)
                self.assertEqual((answer.status_code, answer["Location"]), (302, reverse("samples") + back if back else came_from))


class NotAsPlannedTests(WorkerCase):
    def test_asked_twice(self):
        self.ask("country=Freedonia")
        self.ask("country=Freedonia&page=2")
        self.assertEqual(len(self.jobs), 1)
        job, = self.jobs

        def once_more(*about):
            self.ask("country=Freedonia")
            return table_of(*about)
        table_of = making.table_of
        with mock.patch.object(making, "table_of", once_more):
            make_table_task(*job)
        self.assertEqual((self.jobs, self.state()), ([job], "ready"))
        self.ask("country=Freedonia")   # what is there now can have changed since
        self.assertEqual((len(self.jobs), self.state()), (2, "making"))

    def test_asked_again_while_it_waits(self):
        """The job can be lost. So who asks again gets a new one, and there is nothing to do for the old one if it still comes."""
        self.ask()
        with in_a_while(seconds=5):
            self.assertEqual(self.state(), "waiting")
            self.ask()
            self.assertEqual((len(self.jobs), self.state()), (2, "making"))
        with mock.patch.object(making, "table_of") as table_of:
            make_table_task(*self.jobs.pop(0))
        table_of.assert_not_called()
        self.work()
        self.assertEqual(self.numbers(self.take()), [4, 3, 2, 1])

    def test_another_list_takes_the_place_of_the_one_before(self):
        self.ask()
        self.work()
        self.ask("country=Freedonia")
        self.assertEqual(self.kept(), [f"asked:{self.reader.pk}"])
        self.assertNotThere(self.take())
        first = self.jobs[0]
        self.ask()
        with mock.patch.object(making, "table_of") as table_of:
            make_table_task(*first)
        table_of.assert_not_called()   # nobody waits for that one any more
        self.work()
        self.assertEqual(self.numbers(self.take()), [4, 3, 2, 1])

    def test_another_list_while_the_first_one_is_made(self):
        def ask_for_another(*about):
            self.ask()
            return table_of(*about)
        table_of = making.table_of
        self.ask("country=Freedonia")
        with mock.patch.object(making, "table_of", ask_for_another):
            make_table_task(*self.jobs.pop())
        self.assertEqual(self.state(), "making")
        self.assertNotIn(f"file:{self.reader.pk}", self.kept())
        self.work()
        self.assertEqual(self.numbers(self.take()), [4, 3, 2, 1])

    def test_it_cannot_be_made(self):
        self.ask("country=Freedonia&sort=oldest")
        with mock.patch.object(making, "write_table", side_effect=RuntimeError), self.assertLogs(making.logger, "ERROR"):
            self.work()
        self.assertEqual(self.says(), FAILED)
        self.assertContains(self.client.get(reverse("samples")), f'href="{reverse("samples_table")}?country=Freedonia&amp;sort=oldest"')
        self.assertNotThere(self.take())
        self.ask("country=Freedonia&sort=oldest")
        self.assertEqual(self.says(), MAKING)
        self.work()
        self.assertEqual(self.numbers(self.take()), [1, 2, 3])

    def test_the_cache_cannot_keep_it(self):
        self.ask()
        with mock.patch.object(cache, "has_key", return_value=False):
            self.work()
        self.assertEqual(self.state(), "failed")

    def test_nobody_makes_it(self):
        """The worker never begins, or stops in the middle. It never says "making" for ever."""
        self.ask()
        with in_a_while(minutes=59):
            self.assertEqual(self.state(), "waiting")
        with in_a_while(minutes=61):
            self.assertEqual(self.state(), "failed")
            self.ask()
            self.assertEqual((len(self.jobs), self.state()), (2, "making"))
        with mock.patch.object(making, "table_of", side_effect=SystemExit), self.assertRaises(SystemExit):
            make_table_task(*self.jobs.pop())
        with in_a_while(minutes=4):
            self.assertEqual(self.state(), "making")
        with in_a_while(minutes=6):
            self.assertEqual(self.state(), "failed")

    def test_no_worker(self):
        with override_settings(TAXONOMY_WARM_IN_BACKGROUND=False):
            self.assertEqual(self.numbers(self.ask()), [4, 3, 2, 1])
        self.assertEqual((self.jobs, self.kept(), Download.objects.count()), ([], [], 1))

    def test_what_cannot_be_reached(self):
        """Without the queue or the cache it is made at once."""
        with mock.patch.object(make_table_task, "apply_async", side_effect=OSError), self.assertLogs(making.logger, "WARNING"):
            self.assertEqual(self.numbers(self.ask()), [4, 3, 2, 1])
        self.assertIsNone(self.says())
        with mock.patch.object(making, "cache", DummyCache("", {})):
            self.assertEqual(self.numbers(self.ask()), [4, 3, 2, 1])
        self.assertEqual(self.jobs, [])

    def test_it_is_in_the_queue_of_the_loads(self):
        self.assertEqual(settings.CELERY_TASK_ROUTES[make_table_task.name], {"queue": settings.HEAVY_QUEUE})
