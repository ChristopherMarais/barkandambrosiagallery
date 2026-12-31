"""The numbers on the home page: only the very first visitor waits until they are counted (home_numbers.py)."""
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse

from beetlesgallery.beetles_app import home_numbers, last_numbers, tasks
from beetlesgallery.beetles_app.taxonomy_cache import bump_facts_version
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_taxon

QUEUE = "beetlesgallery.beetles_app.tasks.count_home_numbers_task.apply_async"


class HomeNumbersCase(PageBehaviourCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.ips = make_taxon("T-IPS", scientific_name="Ips typographus", subfamily="Scolytinae", genus="Ips")
        make_beetle(taxon=cls.ips)

    def images(self):
        """How many images the home page says there are."""
        response = self.client.get(reverse("image_browser"))
        self.assertEqual(response.status_code, 200)
        return response.context["total_images"]


@override_settings(GAME_RECOMPUTE_IN_BACKGROUND=True)
class WithAWorkerTests(HomeNumbersCase):
    def setUp(self):
        super().setUp()
        self.queued = self.enterContext(mock.patch(QUEUE))

    def test_the_first_visitor_gets_them_counted(self):
        self.assertEqual(self.images(), 1)
        self.queued.assert_not_called()

    def test_after_a_change_the_last_numbers_are_shown_and_the_worker_counts_again(self):
        self.images()
        make_beetle(taxon=self.ips)
        bump_facts_version(warm=False)
        with mock.patch.object(home_numbers, "count") as counted:
            self.assertEqual(self.images(), 1)
        counted.assert_not_called()
        self.queued.assert_called_once()

        tasks.count_home_numbers_task()
        self.assertEqual(self.images(), 2)
        self.queued.assert_called_once()

    def test_the_worker_counts_once_a_minute_at_most(self):
        self.images()
        for _ in range(3):
            bump_facts_version(warm=False)
            self.images()
        self.queued.assert_called_once()

        cache.delete(home_numbers.ASKED)    # a minute later
        self.images()
        self.assertEqual(self.queued.call_count, 2)

    def test_no_worker_can_be_reached(self):
        self.images()
        make_beetle(taxon=self.ips)
        bump_facts_version(warm=False)
        self.queued.side_effect = OSError("no broker")
        with self.assertLogs(last_numbers.logger, "WARNING"):
            self.assertEqual(self.images(), 2)

    def test_the_heavy_worker_does_it(self):
        self.assertEqual(settings.CELERY_TASK_ROUTES[tasks.count_home_numbers_task.name], {"queue": settings.HEAVY_QUEUE})


@override_settings(GAME_RECOMPUTE_IN_BACKGROUND=False)
class WithoutAWorkerTests(HomeNumbersCase):
    def test_a_change_shows_at_once(self):
        self.assertEqual(self.images(), 1)
        make_beetle(taxon=self.ips)
        bump_facts_version(warm=False)
        with mock.patch(QUEUE) as queued:
            self.assertEqual(self.images(), 2)
        queued.assert_not_called()
