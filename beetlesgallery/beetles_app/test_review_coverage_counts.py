"""The counts on Images -> Coverage: only the very first visitor waits until they are counted (review_coverage.counted)."""
import io
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from beetlesgallery.beetles_app import last_numbers, review_coverage, tasks
from beetlesgallery.beetles_app.test_review_coverage import CoverageCase

QUEUE = "beetlesgallery.beetles_app.tasks.count_coverage_task.apply_async"
LINE = 'data-testid="coverage-counting"'


class CountsCase(CoverageCase):
    def setUp(self):
        super().setUp()
        for key in (review_coverage.CACHE_KEY, review_coverage.ASKED):
            cache.delete(key)
            self.addCleanup(cache.delete, key)
        self.queued = self.enterContext(mock.patch(QUEUE))

    def species(self):
        """(species with images as the page shows them, whether it says that these are the last ones)"""
        response = self.client.get(self.address)
        self.assertEqual(response.status_code, 200)
        return next(line["of"] for line in response.context["lines"] if line["label"] == "Species"), LINE in response.content.decode()

    def made(self, minutes):
        """The counts were made this many minutes ago."""
        found = cache.get(review_coverage.CACHE_KEY)
        cache.set(review_coverage.CACHE_KEY, {**found, "at": timezone.now() - timedelta(minutes=minutes)})


@override_settings(GAME_RECOMPUTE_IN_BACKGROUND=True)
class WithAWorkerTests(CountsCase):
    def test_the_first_visitor_gets_them_counted(self):
        self.assertEqual(self.species(), (1, False))
        self.queued.assert_not_called()

    def test_for_ten_minutes_they_stay(self):
        self.species()
        self.beetle(self.duo)
        self.made(9)
        self.assertEqual(self.species(), (1, False))
        self.queued.assert_not_called()

    def test_then_the_last_ones_are_shown_and_the_worker_counts_again(self):
        self.species()
        self.beetle(self.duo)
        self.made(11)
        with mock.patch.object(review_coverage, "groups_in_use") as counted:
            self.assertEqual(self.species(), (1, True))
            self.assertEqual(self.species(), (1, True))
        counted.assert_not_called()
        self.queued.assert_called_once()     # once a minute at most

        tasks.count_coverage_task()
        self.assertEqual(self.species(), (2, False))
        self.queued.assert_called_once()

    def test_no_worker_can_be_reached(self):
        self.species()
        self.beetle(self.duo)
        self.made(11)
        self.queued.side_effect = OSError("no broker")
        with self.assertLogs(last_numbers.logger, "WARNING"):
            self.assertEqual(self.species(), (2, False))

    def test_the_heavy_worker_does_it(self):
        self.assertEqual(settings.CELERY_TASK_ROUTES[tasks.count_coverage_task.name], {"queue": settings.HEAVY_QUEUE})

    def test_they_are_counted_every_night_and_with_the_order(self):
        for name, again in (("every night", lambda: call_command("recompute_game_scores", stdout=io.StringIO())),
                            ("with the order", tasks.refresh_review_order_task)):
            with self.subTest(name):
                cache.delete(review_coverage.CACHE_KEY)
                again()
                self.assertEqual(set(cache.get(review_coverage.CACHE_KEY)["groups"]["species"]), {"Alphus unus"})


@override_settings(GAME_RECOMPUTE_IN_BACKGROUND=False)
class WithoutAWorkerTests(CountsCase):
    def test_who_comes_after_ten_minutes_waits(self):
        self.species()
        self.beetle(self.duo)
        self.made(11)
        self.assertEqual(self.species(), (2, False))
        self.queued.assert_not_called()
