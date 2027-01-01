"""
Two tables of the game are counted over the whole collection, which takes seconds: how often IBBI-AI was right
(game_reference.model_precision, for the points of an answer) and its calls (game_ai_calls, for the grid games). A player
never waits for that: the last table is used, and the background worker counts again.
"""
import time
from io import StringIO
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse

from beetlesgallery.beetles_app import game, game_ai_calls, game_reference, tasks
from beetlesgallery.beetles_app.game import RANKS
from beetlesgallery.beetles_app.models import ModelPrediction
from beetlesgallery.beetles_app.test_game import GameCase

COUNT = "beetlesgallery.beetles_app.tasks.count_model_precision_task.apply_async"
READ = "beetlesgallery.beetles_app.tasks.read_game_ai_calls_task.apply_async"


class Predictions(GameCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)

    def predict(self, roi, taxon, confidence=0.95, **said):
        return ModelPrediction.objects.create(
            roi=roi, taxon=taxon, valid_species_id=taxon.valid_species_id if taxon else "x", confidence=confidence,
            model_name="IBBI", model_version="1", rank_confidence=said)


@override_settings(GAME_RECOMPUTE_IN_BACKGROUND=True)
class HowOftenTheAIWasRight(Predictions):
    def setUp(self):
        super().setUp()
        self.predict(self.roi(self.t_affinis), self.t_affinis)

    def let_it_get_old(self):
        kept = cache.get(game_reference.PRECISION_CACHE)
        cache.set(game_reference.PRECISION_CACHE, dict(kept, at=time.time() - 2 * 60 * 60), None)
        return kept["table"]

    def test_an_old_table_is_used_and_the_worker_is_asked_once(self):
        game_reference.model_precision()
        last = self.let_it_get_old()
        self.predict(self.roi(self.t_ferr), self.t_ferr)
        with mock.patch(COUNT) as asked, mock.patch.object(game_reference, "count_precision") as counted:
            self.assertEqual(game_reference.model_precision(), last)
            self.assertEqual(game_reference.model_precision(), last)
        counted.assert_not_called()
        asked.assert_called_once()
        tasks.count_model_precision_task()
        self.assertEqual(set(game_reference.model_precision()), {("IBBI", "species", "xyleborus affinis"),
                                                                 ("IBBI", "species", "xyleborus ferrugineus")})

    def test_an_answer_never_counts_it(self):
        game_reference.model_precision()
        self.let_it_get_old()
        for _ in range(3):
            self.predict(self.roi(self.t_affinis, validated=False), self.t_affinis)
        self.client.force_login(self.user)
        rnd, _ = self.play("classify")
        open_one = next(i for i, item in enumerate(rnd.items) if not item["check"])
        rnd.items = [rnd.items[open_one]]
        rnd.save(update_fields=["items"])
        with mock.patch(COUNT) as asked, mock.patch.object(game_reference, "count_precision") as counted:
            said = self.client.post(reverse("game_answer", args=[rnd.id]),
                                    {"index": 0, "subfamily": "Scolytinae", "item_later": True},
                                    content_type="application/json")
        self.assertEqual(said.status_code, 200, said.content)
        counted.assert_not_called()
        asked.assert_called_once()

    def test_a_job_that_comes_late_does_not_count_twice(self):
        game_reference.model_precision()
        with mock.patch.object(game_reference, "count_precision") as counted:
            tasks.count_model_precision_task()
            counted.assert_not_called()
            self.let_it_get_old()
            tasks.count_model_precision_task()
            counted.assert_called_once()

    def test_without_a_table_or_a_worker_it_is_counted_at_once(self):
        with mock.patch(COUNT) as asked:
            self.assertTrue(game_reference.model_precision())   # the first one ever
        asked.assert_not_called()
        for no_worker in (override_settings(GAME_RECOMPUTE_IN_BACKGROUND=False),
                          mock.patch(COUNT, side_effect=OSError("no connection"))):
            self.let_it_get_old()
            ModelPrediction.objects.all().delete()
            with self.subTest(no_worker=no_worker), no_worker:
                self.assertEqual(game_reference.model_precision(), {})
            self.predict(self.roi(self.t_affinis), self.t_affinis)

    def test_the_night_counts_it_before_the_points(self):
        game_reference.model_precision()
        self.predict(self.roi(self.t_ferr), self.t_ferr)
        call_command("recompute_game_scores", stdout=StringIO())
        self.assertIn(("IBBI", "species", "xyleborus ferrugineus"), game_reference.model_precision())

    def test_it_counts_what_it_always_counted(self):
        """One prediction after the other, as it was counted before."""
        ranks = [{}, {"genus": {"value": "XYLEBORUS", "confidence": 0.97}}, {"genus": {"value": "Ips", "confidence": 0.99}},
                 {"tribe": {"value": "Xyleborini", "confidence": 0.5}, "subfamily": {"value": "Scolytinae", "confidence": 0.9}},
                 {"species": {"value": "Ips typographus", "confidence": 0.99}}, {"genus": None}]
        for really in (self.t_affinis, self.t_plat):
            for said in (self.t_affinis, self.t_ferr, None):
                for confidence in (0.89, 0.9):
                    for more in ranks:
                        self.predict(self.roi(really), said, confidence, **more)
        self.predict(self.roi(self.t_affinis, validated=False), self.t_affinis)   # nobody validated it
        gone = self.roi(self.t_affinis)
        self.predict(gone, self.t_affinis)
        gone.is_deleted = True
        gone.save(update_fields=["is_deleted"])
        want = {}
        for p in ModelPrediction.objects.select_related("roi__taxon", "taxon"):
            if not p.roi.bbox_is_validated or p.roi.is_deleted:
                continue
            calls = {r: (v["value"], v["confidence"]) for r, v in p.rank_confidence.items() if v and r != "species"}
            if p.taxon:
                calls["species"] = (f"{p.taxon.genus} {p.taxon.species}", p.confidence)
            for rank, (name, confidence) in calls.items():
                if confidence >= 0.9:
                    truth = p.roi.taxon
                    right = f"{truth.genus} {truth.species}" if rank == "species" else getattr(truth, rank)
                    was, checked = want.get((p.model_name, rank, name.lower()), (0, 0))
                    want[p.model_name, rank, name.lower()] = was + (name.lower() == right.lower()), checked + 1
        self.assertEqual(game_reference.count_precision(), want)
        self.assertEqual({rank for _, rank, _ in want}, set(RANKS) - {"tribe"})


@override_settings(GAME_RECOMPUTE_IN_BACKGROUND=True)
class TheAIsCalls(Predictions):
    """With a collection so large that reading its predictions takes seconds (AT_ONCE)."""

    def setUp(self):
        super().setUp()
        self.addCleanup(game_ai_calls._calls.update, version=None, rois=[], by_name={}, by_rank={})
        self.another_process()
        self.first = self.roi(self.t_affinis, validated=False)
        self.predict(self.first, self.t_affinis)
        game_ai_calls.refresh()
        self.large = mock.patch.object(game_ai_calls, "AT_ONCE", 0)
        self.large.start()
        self.addCleanup(mock.patch.stopall)

    def another_process(self):
        game_ai_calls._calls.update(version=None, rois=[], by_name={}, by_rank={})

    def drawn(self):
        return set(game_ai_calls.draw(game.open_rois(), "subfamily", None, 0.0, 1.01, 100))

    def upload(self):
        roi = self.roi(self.t_ferr, validated=False)
        self.predict(roi, self.t_ferr)
        return roi

    def test_after_an_upload_the_last_calls_are_used_and_the_worker_is_asked_once(self):
        new = self.upload()
        with mock.patch(READ) as asked, mock.patch.object(game_ai_calls, "_load") as read:
            game_ai_calls.refresh()
            self.assertEqual(self.drawn(), {self.first.id})
            self.upload()   # one after the other, as in a long upload
            game_ai_calls.refresh()
            self.another_process()   # it takes what was read last
            game_ai_calls.refresh()
            self.assertEqual(self.drawn(), {self.first.id})
        read.assert_not_called()
        asked.assert_called_once()
        tasks.read_game_ai_calls_task()
        self.another_process()
        with mock.patch(READ), mock.patch.object(game_ai_calls, "_load") as read:
            game_ai_calls.refresh()
        read.assert_not_called()
        self.assertIn(new.id, self.drawn())
        self.assertEqual(len(self.drawn()), 3)

    def test_only_the_last_calls_are_kept(self):
        for _ in range(3):
            self.upload()
            game_ai_calls.read_again()
        version, rois, *_ = cache.get(game_ai_calls.KEY)
        self.assertEqual((version, len(rois)), (game_ai_calls._newest(), 4))
        self.assertEqual(cache.get(game_ai_calls.KEY_VERSION), version)

    def test_a_job_that_comes_late_does_not_read_twice(self):
        self.upload()
        tasks.read_game_ai_calls_task()
        with mock.patch.object(game_ai_calls, "_load") as read:
            tasks.read_game_ai_calls_task()
        read.assert_not_called()

    def test_without_calls_or_a_worker_they_are_read_at_once(self):
        cache.clear()
        self.another_process()
        with mock.patch(READ):
            game_ai_calls.refresh()   # nothing was ever read
        self.assertEqual(self.drawn(), {self.first.id})
        for no_worker in (override_settings(GAME_RECOMPUTE_IN_BACKGROUND=False),
                          mock.patch(READ, side_effect=OSError("no connection"))):
            cache.delete(game_ai_calls.ASKED)
            new = self.upload()
            with self.subTest(no_worker=no_worker), no_worker:
                game_ai_calls.refresh()
                self.assertIn(new.id, self.drawn())

    def test_a_small_collection_needs_no_worker(self):
        self.large.stop()
        new = self.upload()
        with mock.patch(READ) as asked:
            game_ai_calls.refresh()
        asked.assert_not_called()
        self.assertIn(new.id, self.drawn())


class Queues(GameCase):
    def test_both_jobs_wait_behind_the_quick_ones(self):
        for task in (tasks.count_model_precision_task, tasks.read_game_ai_calls_task):
            with self.subTest(task=task.name):
                self.assertEqual(settings.CELERY_TASK_ROUTES[task.name], {"queue": settings.HEAVY_QUEUE})
