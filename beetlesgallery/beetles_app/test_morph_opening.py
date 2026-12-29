"""
The game opens without waiting for the list of photos of the Morphology game, and that list is worked out faster. What is
in it did not change: it is compared here with the rule itself, written out in plain Python over the same made-up photos.
"""
import random
from collections import defaultdict
from datetime import timedelta
from unittest import mock

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import morph_game
from beetlesgallery.beetles_app import morph_game_rules as rules
from beetlesgallery.beetles_app.models import (
    AnswerPoints,
    Beetles,
    GameAnswer,
    GameReport,
    GameRound,
    ImageAsset,
    LabelReview,
    ModelPrediction,
    MorphGameAnswer,
)
from beetlesgallery.beetles_app.test_morph_game import MorphGameBase
from beetlesgallery.beetles_app.testing import make_beetle, make_image, make_taxon

NOTHING_THERE = {"M-9": [("", 0, "dorsal", "")]}   # photos of a species that nobody has written a trait of


class OpeningTheGameTests(MorphGameBase):
    def whole_list_is_asked_for(self, times):
        """A context in which the whole list has to be asked for this many times."""
        asked = mock.patch.object(morph_game, "_eligible_pool", wraps=morph_game._eligible_pool)
        self.addCleanup(lambda: self.assertEqual(spy.call_count, times))
        spy = asked.start()
        self.addCleanup(asked.stop)

    def test_the_page_opens_without_the_list(self):
        self._seed_four_species()
        self.whole_list_is_asked_for(0)
        self.client.force_login(self.player)
        self.assertEqual(self.client.get(reverse("game_home")).status_code, 200)
        self.assertTrue(morph_game.available())
        self.assertTrue(morph_game.available("locate"))

    def test_what_is_not_among_the_first_photos_is_found_in_the_list(self):
        self._seed_four_species()
        self.whole_list_is_asked_for(2)
        with mock.patch.object(morph_game, "_first_photos", return_value=NOTHING_THERE):
            self.assertTrue(morph_game.available())
            self.assertTrue(morph_game.available("locate"))
            self.assertTrue(morph_game.available())   # known by now

    def test_nothing_to_ask(self):
        self._make_species_with_specimen("M-9", "Testus nonus")
        self.assertFalse(morph_game.available())
        self.assertFalse(morph_game.available("locate"))

    def test_the_first_photos_follow_the_same_rules(self):
        beetles = [seeded["beetle"] for seeded in self._seed_four_species().values()]
        fine, reported, *hidden = beetles
        GameReport.objects.create(roi=reported, reporter=self.other, reason=GameReport.Reason.BAD_IMAGE)
        for beetle in hidden:
            for player in (self.player, self.other):
                MorphGameAnswer.objects.create(player=player, beetle_id=str(beetle.pk), choice=MorphGameAnswer.Choice.NOT_VISIBLE,
                                               subject=f"species:{beetle.depicts_valid_name_id}", question=f"{beetle.pk}"[:40])
        morph_game.clear_cache()
        self.assertEqual([*morph_game._first_photos()], [fine.depicts_valid_name_id])
        with mock.patch.object(morph_game, "FIRST_PHOTOS", 0):
            self.assertEqual(morph_game._first_photos(), {})

    def test_just_enough_right_answers(self):
        """7 of 10 right is enough to be a proof, and one answer is not. 3 of 10 right is not yet too few when there is another proof."""
        rnd = GameRound.objects.create(player=self.other, mode=GameRound.Mode.CLASSIFY)
        for n, (right, answers, other_proof) in enumerate(((7, 10, False), (6, 10, False), (1, 1, False), (3, 10, True), (2, 10, True))):
            beetle = self._make_species_with_specimen(f"M-{right}", f"Testus num{right}")[2]
            Beetles.objects.filter(pk=beetle.pk).update(bbox_is_validated=other_proof)
            for number in range(answers):
                GameAnswer.objects.create(round=rnd, player=self.other, mode=GameRound.Mode.CLASSIFY, index=10 * n + number,
                                          roi=beetle, is_check=True, correct_species=number < right)
        morph_game.clear_cache()
        self.assertEqual({*morph_game._eligible_pool()}, {"M-7", "M-3"})


class TheSameListTests(MorphGameBase):
    """Many photos, each with other reports, reviews, predictions and answers of players about it."""

    def setUp(self):
        super().setUp()
        dice, now = random.Random(918), timezone.now()
        species = [make_taxon(valid_species_id=f"L-{n}", scientific_name=f"Listus {name}", genus="Listus", species=name)
                   for n, name in enumerate(("primus", "secundus", "tertius"))]
        rnd = GameRound.objects.create(player=self.other, mode=GameRound.Mode.CLASSIFY)
        index = 0
        for _ in range(90):
            size = dice.choice(((None, None), (800, 600), (800, 600), (400, 400), (300, 900), (0, 0)))
            beetle = make_beetle(
                image=make_image(image_width=size[0], image_height=size[1]), taxon=dice.choice((*species, *species, None)),
                aspect=dice.choice(("dorsal", "Dorsal", "lateral", "dorso-lateral", "label", "A Label", "", None)),
                specimen_sex=dice.choice(("male", "f", "", None)), bbox_x=0.1, bbox_y=0.1, bbox_width=dice.choice((0.5, 0.4, 0.4, 0)), bbox_height=0.5,
                bbox_is_validated=dice.random() < 0.3)
            its = Beetles.objects.filter(pk=beetle.pk)
            its.update(bbox_validated_at=dice.choice((None, now)), is_deleted=dice.random() < 0.05)
            ImageAsset.objects.filter(pk=beetle.image_asset_id).update(is_validated=dice.random() < 0.9, is_deleted=dice.random() < 0.05)
            if dice.random() < 0.3:
                report = GameReport.objects.create(roi=beetle, reporter=self.player, reason=GameReport.Reason.BAD_IMAGE,
                                                   status=dice.choice((GameReport.Status.OPEN, GameReport.Status.CONFIRMED)))
                GameReport.objects.filter(pk=report.pk).update(created_at=now + dice.choice((-1, 1)) * timedelta(hours=1))
            for decision in dice.choice(((), (), (LabelReview.Decision.ACCEPTED,), (LabelReview.Decision.DISMISSED,))):
                LabelReview.objects.create(roi=beetle, decision=decision, reviewed_by=self.curator)
            for number, confidence in enumerate(dice.choice(((), (), (0.5,), (0.75,), (0.8, 0.9)))):   # two of one photo count as one
                ModelPrediction.objects.create(roi=beetle, valid_species_id="L-0", confidence=confidence, model_name=f"test-{number}", model_version="1")
            right = dice.choice((0, 0.25, 0.7, 1))
            for _ in range(dice.choice((0, 0, 1, 2, 4, 5))):
                index += 1
                answer = GameAnswer.objects.create(
                    round=rnd, player=self.other, mode=GameRound.Mode.CLASSIFY, index=index, roi=beetle, is_check=dice.random() < 0.95,
                    skipped=dice.random() < 0.1, score_hold=dice.random() < 0.1, correct_subfamily=dice.random() < right, correct_species=dice.choice((None, None, False)))
                if dice.random() < 0.2:
                    AnswerPoints.objects.create(answer=answer, points=dice.choice((0, 2.5)), basis=AnswerPoints.Basis.TRUTH)
        morph_game.clear_cache()

    def rule(self, beetle):
        """How many proofs there are that people can see what is on this photo. None when it is not one for the game."""
        image, answers = beetle.image_asset, beetle.game_answers.filter(is_check=True, skipped=False, score_hold=False)
        right = sum((True in (its := (one.correct_subfamily, one.correct_species)) and False not in its)
                    or AnswerPoints.objects.filter(answer=one, points__gt=0).exists() for one in answers)
        proofs = [
            beetle.bbox_is_validated or beetle.label_reviews.filter(decision=LabelReview.Decision.ACCEPTED).exists(),
            any(one.confidence >= 0.75 for one in beetle.predictions.all()),
            len(answers) >= 2 and right / len(answers) >= 0.7]
        is_reported = any(one.status == GameReport.Status.OPEN and not (beetle.bbox_validated_at and beetle.bbox_validated_at >= one.created_at)
                          for one in beetle.game_reports.all())
        is_small = any(whole and round(whole * part) < 160 for whole, part in (
            (image.image_width, beetle.bbox_width), (image.image_height, beetle.bbox_height)))
        is_out = (beetle.is_deleted or image.is_deleted or not image.is_validated or not beetle.bbox_width or not beetle.depicts_valid_name_id
                  or "label" in (beetle.aspect or "").lower() or is_reported or is_small or len(answers) >= 4 and right / len(answers) < 0.3)
        return None if is_out or not any(proofs) else sum(map(bool, proofs))

    def test_it_is_what_the_rule_says(self):
        expected, seen = defaultdict(list), set()
        for beetle in Beetles.objects.select_related("image_asset"):
            seen.add(proofs := self.rule(beetle))
            if proofs:
                expected[beetle.depicts_valid_name_id].append(
                    (str(beetle.pk), proofs, rules.canonical_orientation(beetle.aspect), rules.canonical_sex(beetle.specimen_sex)))
        self.assertLessEqual({None, 1, 2}, seen)   # else there is not much to compare
        self.assertGreater(sum(map(len, expected.values())), 15)
        pool = morph_game._eligible_pool()
        self.assertEqual(pool, {species: sorted(photos, key=lambda one: (-one[1], one[0])) for species, photos in expected.items()})
        self.assertEqual([*pool], ["L-0", "L-1", "L-2"])

    def test_the_database_looks_at_no_photo_by_itself(self):
        with CaptureQueriesContext(connection) as asked:
            morph_game._eligible_pool()
        [question] = [one["sql"] for one in asked.captured_queries if "morph_proof_count" in one["sql"]]
        self.assertIn('"beetles"."id" IN (SELECT', question)
        self.assertNotIn('= ("beetles"."id")', question)   # a part that is asked again for each photo
