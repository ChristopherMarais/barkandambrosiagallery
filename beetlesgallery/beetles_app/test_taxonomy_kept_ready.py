"""
The stored pages of the Taxonomy section (taxonomy_cache.py): what people do in the games throws away only what shows it,
and one job at a time makes the pages again, in parts, once nothing changes any more.
"""
import time
from itertools import count
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings

from beetlesgallery.beetles_app import (
    areas,
    fact_game_rules,
    fact_game_scores,
    home_numbers,
    image_previews,
    knowledge,
    knowledge_edits,
    knowledge_people,
    morph_game_scores,
    tasks,
)
from beetlesgallery.beetles_app import taxonomy_cache as stored
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer, FactGameReader
from beetlesgallery.beetles_app.knowledge_views import get_fact
from beetlesgallery.beetles_app.models import AreaGrant, KnowledgeEdit, KnowledgeVote, MorphPartConsensus
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase
from beetlesgallery.beetles_app.testing import make_beetle, make_image

Choice = FactGameAnswer.Choice
number = count(1)


class WhatThrowsPagesAwayTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load()
        self.proven = self.reader("proven", True)
        self.learning = self.reader("learning", False)

    def reader(self, name, proven):
        user = get_user_model().objects.create_user(name, password="pw")
        FactGameReader.objects.create(player=user, proven=proven)
        return user

    def thrown_away(self, act):
        before = stored.get_facts_version(), stored.get_texts_version()
        with self.captureOnCommitCallbacks(execute=True):
            act()
        after = stored.get_facts_version(), stored.get_texts_version()
        return [name for name, old, new in zip(("pages", "search"), before, after) if old != new]

    def answers(self, player, choice, fact_id="f1"):
        """As the game does it: the question is handed out first, and answered later."""
        row = FactGameAnswer.objects.create(player=player, question=f"q{next(number)}", fact_id=fact_id, subject="species:T-1",
                                            section="hosts", predicate="has_host", source_id="doi:a", source_shown=True)
        row.choice = choice
        row.save(update_fields=["choice"])

    def test_an_answer_that_no_page_shows_leaves_them(self):
        for name, player, choice, fact_id in (
            ("yes, of somebody who is still learning", self.learning, Choice.YES, "f1"),
            ("no, of somebody who is still learning", self.learning, Choice.NO, "f1"),
            ("a skip", self.proven, Choice.SKIP, "f1"),
            ("the source can't be opened", self.proven, Choice.NO_ACCESS, "f1"),
            ("another answer picked", self.proven, Choice.WRONG_OPT, "f1"),
            ("a made-up statement", self.proven, Choice.YES, ""),
        ):
            with self.subTest(name):
                self.assertEqual(self.thrown_away(lambda: self.answers(player, choice, fact_id)), [])

    def test_the_answer_of_a_proven_reader_is_on_the_page_at_once(self):
        self.assertNotContains(self.page(), "game-signal-confirmed")
        self.assertEqual(self.thrown_away(lambda: self.answers(self.proven, Choice.YES)), ["pages"])
        self.assertContains(self.page(), "game-signal-confirmed")

    def test_the_answers_count_from_the_moment_their_reader_is_proven(self):
        self.answers(self.learning, Choice.YES)
        self.assertNotContains(self.page(), "game-signal-confirmed")
        with mock.patch.object(fact_game_rules, "proven", return_value=True):
            self.assertEqual(self.thrown_away(lambda: fact_game_scores.count_again({self.learning.pk})), ["pages"])
        self.assertContains(self.page(), "game-signal-confirmed")

    def test_the_answers_of_a_deleted_reader_leave_the_page(self):
        self.answers(self.proven, Choice.YES)
        self.assertContains(self.page(), "game-signal-confirmed")
        self.assertEqual(self.thrown_away(self.proven.delete), ["pages"])
        self.assertNotContains(self.page(), "game-signal-confirmed")

    def test_a_flag_leaves_the_search_and_an_update_does_not(self):
        flag = lambda: knowledge_people.flag_fact(get_fact("f1"), self.learning, reason=KnowledgeVote.Reason.DOUBTFUL)  # noqa: E731
        self.assertEqual(self.thrown_away(flag), ["pages"])

        editor = self.reader("editor", False)
        AreaGrant.objects.create(user=editor, area=areas.FACTS)
        self.assertEqual(knowledge.search_all("Larix decidua"), [])
        update = lambda: knowledge_edits.suggest(  # noqa: E731
            editor, KnowledgeEdit.Kind.CORRECT, fact=get_fact("f1"), typed={"label": "Larix decidua"}, note="In the source")
        self.assertEqual(self.thrown_away(update), ["pages", "search"])
        self.assertTrue(knowledge.search_all("Larix decidua"))

    def test_the_search_and_the_home_page_are_ready_right_after_an_answer(self):
        found = knowledge.search_all("Testus")
        home_numbers.numbers()
        self.answers(self.proven, Choice.YES)
        cache.delete_many([key for key in cache._cache if "search_q" in key])
        with mock.patch.object(stored, "_build_search_index") as built, mock.patch.object(home_numbers, "count") as counted:
            self.assertEqual(knowledge.search_all("Testus"), found)
            self.assertEqual(knowledge.search_all("unus")[0]["species_id"], "T-1")
            home_numbers.numbers()
        built.assert_not_called()
        counted.assert_not_called()

    def test_only_a_settled_part_of_morphology_stands_on_a_page(self):
        part = {"subject": "species:T-1", "body_region": "thorax", "x": 0.5, "y": 0.5}
        self.assertEqual(self.thrown_away(lambda: MorphPartConsensus.objects.create(beetle_id="1", body_part="scutellum", **part)), [])
        self.assertEqual(self.thrown_away(lambda: MorphPartConsensus.objects.create(beetle_id="1", body_part="pronotum", settled=True, **part)),
                         ["pages"])
        # Nobody's answer holds this one up any more
        self.assertEqual(self.thrown_away(lambda: morph_game_scores.recompute_consensus("1", "pronotum")), ["pages"])
        self.assertFalse(MorphPartConsensus.objects.get(body_part="pronotum").settled)


@override_settings(GAME_RECOMPUTE_IN_BACKGROUND=True)
class OneJobTests(KnowledgeCase):
    GROUPS = [("subfamily", "Scolytinae"), ("tribe", "Testini"), ("genus", "Testus")]

    def setUp(self):
        super().setUp()
        self.load()
        make_beetle(taxon=self.one, image=make_image(thumb_small="thumbnails/ke/pt/1.webp", image_file="originals/ke/pt/1.jpg"))
        cache.clear()
        stored.clear_local_cache()
        self.queued = self.enterContext(mock.patch.object(tasks.warm_taxonomy_browser_cache_task, "apply_async"))
        self.previews = self.enterContext(mock.patch.object(tasks.warm_taxonomy_previews_task, "apply_async"))
        self.made = []
        real = stored.get_group_panel_data
        self.enterContext(mock.patch.object(stored, "get_group_panel_data", side_effect=lambda *group: self.make(real, *group)))

    def make(self, real, *group):
        self.made.append(group)
        return real(*group)

    def change(self):
        with self.captureOnCommitCallbacks(execute=True):
            stored.bump_facts_version()

    def job(self):
        with self.captureOnCommitCallbacks(execute=True):
            return tasks.warm_taxonomy_browser_cache_task()

    def asked(self):
        """After how many seconds each job was asked to start, since this was last looked at."""
        found = [call.kwargs["countdown"] for call in self.queued.call_args_list]
        self.queued.reset_mock()
        return found

    def test_however_much_changes_one_job_waits(self):
        self.change()
        self.assertEqual(self.asked(), [2])
        for seconds in (5, 40, 600):
            with mock.patch("django.core.cache.backends.locmem.time.time", return_value=time.time() + seconds):
                self.change()
        self.assertEqual(self.asked(), [])

    def test_the_long_part_waits_until_nothing_changes_any_more(self):
        self.change()
        self.asked()
        self.job()
        self.assertIsNotNone(cache.get(stored.LEGACY_OVERVIEW_KEY))   # what everybody opens is ready at once
        self.assertIsNotNone(cache.get(stored.LEGACY_TREE_KEY))
        self.assertEqual((self.made, self.asked()), ([], [60]))

        self.change()
        self.job()
        self.assertEqual((self.made, self.asked()), ([], [60]))

        self.assertTrue(self.job()["finished"])
        self.assertEqual((self.made, self.asked()), (self.GROUPS, []))
        with mock.patch.object(stored, "_build_search_index") as built:
            knowledge.search_all("Testus")
        built.assert_not_called()

        self.change()   # and from the beginning
        self.assertEqual(self.asked(), [2])

    def test_other_jobs_go_first_after_every_part(self):
        self.enterContext(mock.patch.object(stored, "WARM_PART_SECONDS", 0))
        for made in range(1, 4):
            self.assertFalse(self.job()["finished"])
            self.assertEqual((self.made, self.asked()), (self.GROUPS[:made], [0]))
        summary = self.job()
        self.assertEqual((summary["finished"], summary["groups"], summary["species_with_images"]), (True, 3, 1))
        self.assertEqual((self.made, self.asked()), (self.GROUPS, []))

    def test_a_change_stops_it_and_only_one_job_waits(self):
        def meanwhile(sections):
            stored.bump_facts_version()
            return sections

        with mock.patch.object(stored, "_freeze_sections", side_effect=meanwhile):
            self.assertFalse(self.job()["finished"])
        self.assertEqual((self.made, self.asked()), (self.GROUPS[:1], [2]))

    def test_the_photos_are_looked_at_only_when_they_changed(self):
        lists = self.enterContext(mock.patch.object(stored, "warm_species_images", wraps=stored.warm_species_images))
        self.change()
        self.job()
        self.job()
        self.assertEqual((lists.call_count, self.previews.call_count), (1, 1))
        self.change()
        self.job()
        self.job()
        self.assertEqual((lists.call_count, self.previews.call_count), (1, 1))

        with mock.patch.object(image_previews, "ensure_preview", return_value=(None, None)):
            stored.warm_taxonomy_previews()   # the small photos of the first ones: from now on it can be asked for again
        with self.captureOnCommitCallbacks(execute=True):
            make_beetle(taxon=self.two, image=make_image(thumb_small="thumbnails/ke/pt/2.webp"))
        self.job()
        self.job()
        self.assertEqual((lists.call_count, self.previews.call_count), (2, 2))

    def test_after_making_small_photos_the_pages_are_asked_for(self):
        with mock.patch.object(image_previews, "ensure_preview", return_value=("made", None)), \
                self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(stored.warm_taxonomy_previews()["built"], 2)
        self.assertEqual((self.made, self.asked()), ([], [2]))
        self.job()
        self.job()
        self.assertEqual(self.made, self.GROUPS)
        self.previews.assert_not_called()   # else the two jobs would ask for each other for ever

    def test_after_a_deploy_nothing_is_waited_for(self):
        self.assertTrue(self.job()["finished"])
        self.assertEqual((self.made, self.asked()), (self.GROUPS, []))
        self.previews.assert_called_once()

    @override_settings(GAME_RECOMPUTE_IN_BACKGROUND=False)
    def test_without_a_worker_it_is_done_in_one_go(self):
        self.enterContext(mock.patch.object(stored, "WARM_PART_SECONDS", 0))
        self.assertTrue(self.job()["finished"])
        self.assertEqual((self.made, self.asked()), (self.GROUPS, []))
