"""
"Most useful first" (review_order.py): the rule on made-up beetles, then what it reads from the site and stores. All names
are made up. Which species are pests is in the facts, so no real one is named here either.
"""
import random
from collections import Counter
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase

from beetlesgallery.beetles_app import bulk_validate, knowledge_edits, review_order
from beetlesgallery.beetles_app.models import (Beetles, GameReport, ImageAsset, KnowledgeEdit, KnowledgeFact, ModelPrediction,
                                               ReviewOrder, ReviewPest)
from beetlesgallery.beetles_app.review_order import (ENOUGH, PEST, PEST_FIRST, PEST_TIMES, STOPPED, Known, Name, Waiting, in_order,
                                                     name_of, reason, species_of)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon


def images(species, n=1, tribe="Alphini"):
    genus = species.split(" ")[0]
    return [Waiting(image=f"{species} {i:03}", roi=f"{species} {i:03}", tribe=tribe, genus=genus,
                    species="" if species == genus else species, ready=True) for i in range(n)]


def known(tribes=("Alphini",), seen=(), sides=None, **have):
    """Known, from Alphus_unus=3 and so on. Every genus in it has a validated beetle."""
    specimens = Counter({name.replace("_", " "): n for name, n in have.items()})
    return Known(specimens, {name.split(" ")[0] for name in specimens}, set(tribes), set(seen), sides or {})


def names(waiting):
    return [w.species or w.genus for w in waiting]


class TheRuleTests(SimpleTestCase):
    def test_first_one_image_for_each_genus_without_a_validated_photo(self):
        got = in_order(images("Alphus unus", 3) + images("Betus unus", 9) + images("Betus duo", 2) + images("Gammus unus", 4),
                       known(Alphus_unus=0), {"Alphus unus": PEST})
        self.assertEqual(names(got)[:3], ["Betus unus", "Gammus unus", "Alphus unus"])   # most images first, one of each

    def test_a_genus_of_a_tribe_without_one_comes_before_the_other_genera(self):
        got = in_order(images("Betus unus", 9) + images("Gammus unus", 1, tribe="Gammini"), known(Alphus_unus=1))
        self.assertEqual(names(got)[:2], ["Gammus unus", "Betus unus"])

    def test_a_genus_without_a_tribe_opens_no_tribe(self):
        got = in_order(images("Betus unus", 1, tribe="") + images("Gammus unus", 9), known(Alphus_unus=1))
        self.assertEqual(names(got)[:2], ["Gammus unus", "Betus unus"])

    def test_a_pest_opens_its_genus(self):
        got = in_order(images("Betus unus", 9) + images("Betus duo", 1), known(), {"Betus duo": PEST})
        self.assertEqual(names(got)[0], "Betus duo")

    def test_then_pests_until_each_has_enough_to_start_with(self):
        have = known(Alphus_unus=0, Alphus_duo=3, Alphus_tres=0)
        got = in_order(images("Alphus unus", 20) + images("Alphus duo", 20) + images("Alphus tres", 20), have,
                       {"Alphus unus": PEST, "Alphus duo": PEST})
        first = PEST_FIRST + (PEST_FIRST - 3)
        self.assertEqual(Counter(names(got)[:first]), {"Alphus unus": PEST_FIRST, "Alphus duo": PEST_FIRST - 3})
        self.assertEqual(names(got)[:3], ["Alphus unus"] * 3)   # the one with the fewest catches up first
        self.assertEqual(names(got)[first], "Alphus tres")      # then the others join in

    def test_a_species_that_was_only_intercepted_counts_half(self):
        got = in_order(images("Alphus unus", 5) + images("Alphus duo", 5), known(Alphus_unus=0, Alphus_duo=0),
                       {"Alphus unus": PEST, "Alphus duo": STOPPED})
        self.assertEqual(names(got)[:6], ["Alphus duo", "Alphus unus", "Alphus unus", "Alphus duo", "Alphus unus", "Alphus unus"])

    def test_then_all_species_in_turns_the_one_with_the_fewest_first(self):
        got = in_order(images("Alphus unus", 3) + images("Alphus duo", 3) + images("Alphus tres", 3),
                       known(Alphus_unus=2, Alphus_duo=0, Alphus_tres=1))
        self.assertEqual(names(got)[:3], ["Alphus duo", "Alphus duo", "Alphus tres"])
        self.assertEqual(Counter(names(got)[:6]), {"Alphus duo": 3, "Alphus tres": 2, "Alphus unus": 1})

    def test_pests_come_more_often_than_the_others(self):
        got = in_order(images("Alphus unus", 200) + images("Alphus duo", 200), known(Alphus_unus=5, Alphus_duo=5), {"Alphus unus": PEST})
        some = Counter(names(got)[:200])
        self.assertAlmostEqual(some["Alphus unus"] / some["Alphus duo"], PEST_TIMES, delta=0.4)

    def test_of_two_species_with_the_same_number_the_one_with_more_images_comes_first(self):
        got = in_order(images("Alphus unus", 2) + images("Alphus duo", 7), known(Alphus_unus=1, Alphus_duo=1))
        self.assertEqual(names(got)[0], "Alphus duo")

    def test_a_beetle_known_only_to_genus_comes_last(self):
        got = in_order(images("Alphus", 4) + images("Alphus unus", 3), known(Alphus_unus=30))
        self.assertEqual(names(got), ["Alphus unus"] * 3 + ["Alphus"] * 4)

    def test_but_it_does_open_a_genus_when_there_is_nothing_better(self):
        got = in_order(images("Betus", 4) + images("Alphus unus", 3), known(Alphus_unus=0))
        self.assertEqual(names(got)[:2], ["Betus", "Alphus unus"])

    def test_every_image_gets_one_place(self):
        chance = random.Random(3)
        waiting = [w for g in "ABCDEF" for s in "uvwxyz" for w in images(f"{g}us {s}us", chance.randint(0, 40), tribe=f"{g}ini")]
        waiting += images("Aus", 5) + images("Gus", 5)
        pests = {f"{g}us uus": chance.choice([PEST, STOPPED]) for g in "ABC"}
        got = in_order(waiting, known(Aus_uus=4, Bus_vus=30), pests)
        self.assertEqual(sorted(w.image for w in got), sorted(w.image for w in waiting))
        self.assertEqual(got, in_order(list(reversed(waiting)), known(Aus_uus=4, Bus_vus=30), pests))   # always the same order

    def test_nothing_waits(self):
        self.assertEqual(in_order([]), [])


class ThePhotosOfOneSpeciesTests(SimpleTestCase):
    def first(self, *waiting, **have):
        return in_order([w._replace(image=str(n), roi=str(n), tribe="Alphini", genus="Alphus", species="Alphus unus")
                         for n, w in enumerate(waiting)], known(Alphus_unus=1, **have))[0].image

    def test_an_image_multi_validate_can_take_comes_first(self):
        self.assertEqual(self.first(Waiting("", ""), Waiting("", "", ready=True, small=True)), "1")

    def test_a_name_from_a_person_comes_before_one_from_the_ai(self):
        self.assertEqual(self.first(Waiting("", "", by_ai=True), Waiting("", "", small=True)), "1")

    def test_a_new_specimen_comes_before_one_with_a_validated_photo(self):
        self.assertEqual(self.first(Waiting("", "", specimen="S1"), Waiting("", "", specimen="S2", small=True), seen=["S1"]), "1")

    def test_the_other_specimens_come_before_a_second_photo_of_one(self):
        waiting = [w._replace(image=n, specimen=s) for n, (w, s) in enumerate(zip(images("Alphus unus", 5), ["A", "A", "A", "B", "C"]))]
        got = [w.specimen for w in in_order(waiting, known(Alphus_unus=1))]
        self.assertEqual(got[:3], ["A", "B", "C"])

    def test_a_large_beetle_comes_before_a_small_one(self):
        self.assertEqual(self.first(Waiting("", "", small=True, side="dorsal"), Waiting("", "", side="ventral")), "1")

    def test_the_side_with_the_fewest_validated_photos_comes_first(self):
        dorsal, lateral = Waiting("", "", side="dorsal"), Waiting("", "", side="lateral")
        self.assertEqual(self.first(dorsal, lateral), "0")
        self.assertEqual(self.first(dorsal, lateral, sides={"Alphus unus": Counter(dorsal=4, lateral=1)}), "1")


class InWordsTests(SimpleTestCase):
    def test_the_reason(self):
        cases = {
            (0, False, 0): "No validated photo of this genus yet",
            (None, False, 0): "No validated photo of this genus yet",
            (0, True, 0): "No validated photo of this species yet",
            (1, True, 0): "1 validated specimen so far",
            (ENOUGH - 1, True, 0): f"{ENOUGH - 1} validated specimens so far",
            (ENOUGH, True, 0): "",
            (None, True, 0): "",
            (0, False, PEST): "Pest: no validated photo of its genus yet",
            (0, True, PEST): "Pest: no validated photo yet",
            (3, True, PEST): "Pest: 3 validated specimens so far",
            (ENOUGH, True, PEST): f"Pest: {ENOUGH} validated specimens so far",   # it is a pest however many photos it has
            (ENOUGH, True, STOPPED): f"Intercepted at a border: {ENOUGH} validated specimens so far",
            (1234, True, PEST): "Pest: 1\u202f234 validated specimens so far",
            (None, True, PEST): "",
            (0, True, STOPPED): "Intercepted at a border: no validated photo yet",
        }
        for (have, begun, pest), text in cases.items():
            with self.subTest(have=have, begun=begun, pest=pest):
                self.assertEqual(reason(have, begun, pest), text)

    def test_a_name_that_stops_at_the_genus_is_no_species(self):
        self.assertEqual(species_of("Alphus", "unus"), "Alphus unus")
        for genus, species in (("Alphus", "sp. undetermined"), ("Alphus", "Sp. 1"), ("Alphus", ""), ("Alphus", None), (None, "unus"), ("", "")):
            with self.subTest(genus=genus, species=species):
                self.assertEqual(species_of(genus, species), "")

    def test_a_name_that_stops_at_a_higher_rank_is_no_genus(self):
        cases = {   # as the species list writes them: the rank's own name is in the column of the genus too
            ("Alphinae", "Alphini", "", "Alphus", "unus"): Name("Alphinae", "Alphini", "Alphus", "Alphus unus"),
            ("Alphinae", "Alphini", "Alphina", "Alphus", "sp. undetermined"): Name("Alphinae", "Alphini", "Alphus", ""),
            ("Alphinae", "Alphini", "Alphina", "Alphina", "sp. undetermined"): Name("Alphinae", "Alphini", "", ""),
            ("Alphinae", "Alphini", None, "Alphini", "sp. undetermined"): Name("Alphinae", "Alphini", "", ""),
            ("Alphinae", None, None, "Alphinae", "sp. undetermined"): Name("Alphinae", "", "", ""),
        }
        for row, name in cases.items():
            with self.subTest(row=row):
                self.assertEqual(name_of(*row), name)


def fact(species_id, predicate, label="Atlantis", **more):
    return KnowledgeFact.objects.create(fact_id=f"{species_id}-{predicate}-{label}", subject=f"species:{species_id}", section="places",
                                        predicate=predicate, label=label, **more)


def editor_removes(editor, *facts):
    """As on the species' page: it counts at once, and the fact itself stays in the table."""
    for each in facts:
        knowledge_edits.suggest(editor, KnowledgeEdit.Kind.REMOVE, fact=knowledge_edits.put_on([each], fact=each)[0], note="Not in the source.")


class SiteCase(PageBehaviourCase):
    """A few made-up species. unus and duo are of one genus, Betus is of a tribe without a validated photo."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        def taxon(key, tribe, genus, species):
            return make_taxon(key, scientific_name=f"{genus} {species}", subfamily="Alphinae", tribe=tribe, genus=genus, species=species)
        cls.unus, cls.duo = taxon("T1", "Alphini", "Alphus", "unus"), taxon("T2", "Alphini", "Alphus", "duo")
        cls.genus_only = taxon("T3", "Alphini", "Alphus", "sp. undetermined")
        cls.betus = taxon("T4", "Betini", "Betus", "unus")
        cls.tribe_only = taxon("T9", "Betini", "Betini", "sp. undetermined")
        cls.checked = cls.beetle(cls.unus, "validated", depicts_specimen="S1", aspect="dorsal")

    @staticmethod
    def beetle(taxon=None, bbox="unvalidated", image=None, **more):
        image = image or make_image(is_validated=bbox == "validated", image_width=2000, image_height=2000)
        return make_beetle(image, taxon, bbox, **more)

    @staticmethod
    def ai_says(roi, taxon, confidence=0.9):
        return ModelPrediction.objects.create(roi=roi, valid_species_id=taxon.valid_species_id, confidence=confidence, model_name="ibbi_dinov3_400")

    def places(self):
        return [str(o.image_asset_id) for o in ReviewOrder.objects.order_by("place")]


class WhatItReadsTests(SiteCase):
    def test_pests_come_from_the_facts_and_from_people(self):
        fact("T1", "regulated_in")
        fact("T1", "intercepted_in")     # on a list too: that counts
        fact("T2", "intercepted_in")
        self.assertEqual(review_order.pests(), {"Alphus unus": PEST, "Alphus duo": STOPPED})
        ReviewPest.objects.create(species_id="T2", name="Alphus duo")
        self.assertEqual(review_order.pests(), {"Alphus unus": PEST, "Alphus duo": PEST})

    def test_these_are_no_pests(self):
        fact("T1", "regulated_in", in_release=False)      # no longer in the facts
        fact("T2", "occurs_in")
        fact("T3", "regulated_in")                        # not a species
        fact("gone", "regulated_in")                      # not in the species list
        KnowledgeFact.objects.create(fact_id="g", subject="genus:Betus", section="places", predicate="regulated_in", label="Atlantis")
        self.assertEqual(review_order.pests(), {})

    def test_a_fact_that_an_editor_removed_makes_no_pest(self):
        listed, stopped = fact("T1", "regulated_in"), fact("T1", "intercepted_in")
        editor_removes(self.superuser, listed)
        self.assertEqual(review_order.pests(), {"Alphus unus": STOPPED})
        editor_removes(self.superuser, stopped)
        self.assertEqual(review_order.pests(), {})
        self.assertEqual(KnowledgeFact.objects.filter(in_release=True).count(), 2)

    def test_what_is_validated_is_counted_by_specimen(self):
        self.beetle(self.unus, "validated", depicts_specimen="S1", aspect="lateral")   # the same beetle again
        self.beetle(self.unus, "validated", depicts_specimen=" s1 ", aspect="ventral")   # and again, written another way
        self.beetle(self.unus, "validated", depicts_specimen="S2")
        self.beetle(self.unus, "validated")                                             # no specimen ID: a beetle of its own
        self.beetle(self.unus, "validated", depicts_specimen="")
        self.beetle(self.genus_only, "validated")
        self.beetle(self.duo, "validated", aspect="label")                              # a photo of a label
        self.beetle(self.duo, "validated", is_deleted=True)
        self.beetle(self.duo, "validated", image=make_image(is_deleted=True))
        self.beetle(self.betus)
        got = review_order.known()
        self.assertEqual(got.specimens, {"Alphus unus": 4})
        self.beetle(self.tribe_only, "validated")
        with_tribe = review_order.known()
        self.assertEqual((with_tribe.specimens, with_tribe.genera, with_tribe.tribes), (got.specimens, {"Alphus"}, {"Alphini", "Betini"}))
        self.assertEqual((got.genera, got.tribes, got.seen), ({"Alphus"}, {"Alphini"}, {"s1", "s2"}))
        self.assertEqual(got.sides["Alphus unus"], {"dorsal": 1, "lateral": 1, "ventral": 1, "": 3})

    def waiting(self):
        return {w.image: w for w in review_order.waiting_images(review_order.known(), review_order.pests())}

    def test_an_image_is_listed_with_its_name_and_what_is_known_of_it(self):
        roi = self.beetle(self.duo, depicts_specimen="S7", aspect="Dorsal view")
        self.assertEqual(self.waiting(), {roi.image_asset_id: Waiting(
            roi.image_asset_id, roi.pk, "Alphini", "Alphus", "Alphus duo", "s7", "dorsal", ready=True, small=False, by_ai=False, named="T2")})

    def test_ready_means_what_multi_validate_lists(self):
        ready, no_side = self.beetle(self.duo, aspect="dorsal"), self.beetle(self.duo)
        unnamed = self.beetle(aspect="dorsal")
        self.ai_says(unnamed, self.duo)
        got = self.waiting()
        self.assertEqual({w.roi for w in got.values() if w.ready}, {ready.pk})
        self.assertEqual({image.pk for image in bulk_validate.unvalidated_images()}, {ready.image_asset_id})
        self.assertIn(no_side.image_asset_id, got)

    def test_an_image_is_not_ready_for_a_species_that_only_the_ai_names(self):
        """Multi-validate takes "Alphus sp. undetermined", and would validate just that: the species would get no photo."""
        genus_only = self.beetle(self.genus_only, aspect="dorsal")
        self.assertTrue(self.waiting()[genus_only.image_asset_id].ready)      # for the genus it is
        self.ai_says(genus_only, self.duo)
        got = self.waiting()[genus_only.image_asset_id]
        self.assertEqual((got.species, got.by_ai, got.named, got.ready), ("Alphus duo", True, "T3", False))
        self.assertEqual({image.pk for image in bulk_validate.unvalidated_images()}, {genus_only.image_asset_id})

    def test_a_small_beetle_is_marked(self):
        roi = self.beetle(self.duo, image=make_image(image_width=400, image_height=300))   # the box is a fifth of the image
        self.assertTrue(self.waiting()[roi.image_asset_id].small)

    def test_an_unnamed_beetle_counts_for_what_the_ai_says_when_it_is_sure(self):
        sure, unsure, silent = self.beetle(), self.beetle(), self.beetle()
        self.ai_says(sure, self.duo, review_order.AI_SURE)
        self.ai_says(unsure, self.duo, review_order.AI_SURE - 0.01)
        got = self.waiting()
        self.assertEqual((got[sure.image_asset_id].species, got[sure.image_asset_id].by_ai), ("Alphus duo", True))
        self.assertNotIn(unsure.image_asset_id, got)
        self.assertNotIn(silent.image_asset_id, got)

    def test_the_ai_may_name_the_species_of_a_genus_but_not_another_genus(self):
        agrees, differs, named = self.beetle(self.genus_only), self.beetle(self.genus_only), self.beetle(self.duo)
        self.ai_says(agrees, self.duo)
        self.ai_says(differs, self.betus)
        self.ai_says(named, self.betus)
        got = self.waiting()
        self.assertEqual((got[agrees.image_asset_id].species, got[agrees.image_asset_id].by_ai), ("Alphus duo", True))
        self.assertEqual((got[differs.image_asset_id].genus, got[differs.image_asset_id].species), ("Alphus", ""))
        self.assertEqual((got[named.image_asset_id].species, got[named.image_asset_id].by_ai), ("Alphus duo", False))   # a person's name stands

    def test_a_beetle_known_only_to_its_tribe_has_no_place_unless_the_ai_can_say_more(self):
        silent, agrees, differs = (self.beetle(self.tribe_only) for _ in range(3))
        self.ai_says(agrees, self.betus)
        self.ai_says(differs, self.duo)      # of another tribe
        got = self.waiting()
        self.assertEqual(list(got), [agrees.image_asset_id])
        self.assertEqual((got[agrees.image_asset_id].species, got[agrees.image_asset_id].by_ai), ("Betus unus", True))
        self.assertNotIn(silent.image_asset_id, got)
        self.assertNotIn(differs.image_asset_id, got)

    def test_these_do_not_wait(self):
        self.beetle(self.duo, "validated")
        self.beetle(self.duo, aspect="Label")
        self.beetle(self.duo, is_deleted=True)
        self.beetle(self.duo, image=make_image(is_deleted=True))
        flagged = self.beetle(self.duo)
        GameReport.objects.create(roi=flagged, reporter=self.user, reason=GameReport.Reason.BAD_BOX)
        self.assertEqual(self.waiting(), {})

    def test_an_image_counts_for_the_beetle_on_it_that_is_needed_most(self):
        image = make_image(image_width=2000, image_height=2000)
        self.beetle(self.unus, image=image)
        needed = self.beetle(self.betus, image=image)
        self.beetle(self.genus_only, image=image)
        self.assertEqual(self.waiting()[image.pk].roi, needed.pk)

    def test_a_beetle_that_opens_a_genus_is_needed_most_even_without_a_species(self):
        def taxon(key, tribe, genus, species):
            return make_taxon(key, scientific_name=f"{genus} {species}", subfamily="Alphinae", tribe=tribe, genus=genus, species=species)
        fact("T2", "regulated_in")
        image = make_image(image_width=2000, image_height=2000)
        for named in (self.unus, self.duo, self.genus_only):
            self.beetle(named, image=image)
        for named in (taxon("T10", "Alphini", "Gammus", "sp. undetermined"), taxon("T11", "Alphini", "Gammus", "unus"),
                      taxon("T12", "Betini", "Betus", "sp. undetermined")):     # each is needed more than all before it
            needed = self.beetle(named, image=image)
            with self.subTest(named=named.scientific_name):
                self.assertEqual(self.waiting()[image.pk].roi, needed.pk)


class TheStoredOrderTests(SiteCase):
    def setUp(self):
        super().setUp()
        fact("T2", "regulated_in")
        self.common = self.beetle(self.unus, aspect="dorsal")
        self.pest = self.beetle(self.duo, aspect="dorsal")
        self.gap = self.beetle(self.betus)
        self.nameless = self.beetle()

    def test_every_image_with_a_name_gets_its_place(self):
        self.assertEqual(review_order.refresh(), 3)
        self.assertEqual(self.places(), [str(roi.image_asset_id) for roi in (self.gap, self.pest, self.common)])
        rows = {o.roi_id: o for o in ReviewOrder.objects.all()}
        gap, pest, common = rows[self.gap.pk], rows[self.pest.pk], rows[self.common.pk]
        self.assertEqual((gap.place, gap.genus, gap.species, gap.new_genus, gap.pest, gap.ready), (1, "Betus", "Betus unus", True, 0, False))
        self.assertEqual((pest.new_genus, pest.pest, pest.validated, pest.ready), (False, PEST, 0, True))
        self.assertEqual((common.pest, common.validated), (0, 1))

    def test_a_second_run_replaces_the_first(self):
        review_order.refresh()
        self.gap.image_asset.validate(self.superuser)
        self.assertEqual(review_order.refresh(), 2)
        self.assertEqual(self.places(), [str(roi.image_asset_id) for roi in (self.pest, self.common)])

    def test_two_runs_wait_for_each_other_and_read_when_it_is_their_turn(self):
        """A pest that somebody added while another run was busy must not get lost again when that one is stored last."""
        held = []

        def known():
            with connection.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid() AND relation = 'review_order'::regclass "
                               "AND mode = 'ShareRowExclusiveLock' AND granted")
                held.append(cursor.fetchone()[0])
            return read()
        read = review_order.known
        with mock.patch.object(review_order, "known", known):
            review_order.refresh()
        self.assertEqual(held, [1])

    def test_the_nightly_job_works_it_out(self):
        out = StringIO()
        call_command("recompute_game_scores", stdout=out)
        self.assertIn("Most useful first: 3 images in order.", out.getvalue())
        self.assertEqual(ReviewOrder.objects.count(), 3)

    def test_the_job_for_one_player_leaves_it_alone(self):
        get_user_model().objects.create_user("player", password="pw")
        out = StringIO()
        call_command("recompute_game_scores", player="player", stdout=out)
        self.assertNotIn("Most useful first", out.getvalue())
        self.assertFalse(ReviewOrder.objects.exists())

    def test_each_reason_finds_its_images(self):
        stopped = self.beetle(self.betus)
        fact("T4", "intercepted_in")
        review_order.refresh()
        found = {why: {o.pk for o in review_order.because(ImageAsset.objects.all(), why)} for why in review_order.WHY_KEYS}
        self.assertEqual(found, {
            "genus": {self.gap.image_asset_id, stopped.image_asset_id}, "pest": {self.pest.image_asset_id},
            "border": {self.gap.image_asset_id, stopped.image_asset_id},
            "none": {self.gap.image_asset_id, stopped.image_asset_id, self.pest.image_asset_id}, "few": {self.common.image_asset_id}})
        self.assertEqual(review_order.because(ImageAsset.objects.all(), "").count(), ImageAsset.objects.count())
        self.assertEqual(review_order.because(ImageAsset.objects.all(), "nonsense").count(), ImageAsset.objects.count())

    def test_the_reason_is_counted_when_it_is_shown(self):
        self.ai_says(self.nameless, self.duo)
        review_order.refresh()
        ids = [roi.image_asset_id for roi in (self.gap, self.pest, self.common, self.nameless)]
        self.assertEqual(review_order.explain(ids), {
            self.gap.image_asset_id: "No validated photo of this genus yet",
            self.pest.image_asset_id: "Pest: no validated photo yet",
            self.common.image_asset_id: "1 validated specimen so far",
            self.nameless.image_asset_id: "Pest: no validated photo yet (name by IBBI-AI)"})
        self.beetle(self.duo, "validated")   # somebody validated one since
        self.assertEqual(review_order.explain([self.pest.image_asset_id]), {self.pest.image_asset_id: "Pest: 1 validated specimen so far"})
        self.pest.image_asset.validate(self.superuser)
        self.assertEqual(review_order.explain([self.pest.image_asset_id]), {})     # nothing left to review on it

    def test_no_reason_that_is_no_longer_so(self):
        """A pest that got another name today must not be called a pest until the next night, nor be found as one."""
        self.ai_says(self.nameless, self.duo)
        review_order.refresh()

        def now(roi, **changed):
            Beetles.objects.filter(pk=roi.pk).update(**changed)
            image, everything = roi.image_asset_id, ImageAsset.objects.all()
            said = review_order.explain([image]).get(image, "")
            self.assertEqual(review_order.because(everything, "pest").filter(pk=image).exists(), bool(said))     # the two agree
            return said

        self.assertEqual(now(self.pest), "Pest: no validated photo yet")
        for changed, back in (({"taxon": self.unus}, {"taxon": self.duo}), ({"taxon": None}, {"taxon": self.duo}),
                              ({"is_deleted": True}, {"is_deleted": False}),
                              ({"bbox_is_validated": True}, {"bbox_is_validated": False})):     # another box of the image may still wait
            with self.subTest(changed=changed):
                self.assertEqual(now(self.pest, **changed), "")
                self.assertEqual(now(self.pest, **back), "Pest: no validated photo yet")
        self.assertEqual(now(self.nameless), "Pest: no validated photo yet (name by IBBI-AI)")
        for taxon in (self.genus_only, self.duo, self.betus):     # somebody named it today: the next night says what that means
            with self.subTest(named=taxon.scientific_name):
                self.assertEqual(now(self.nameless, taxon=taxon), "")
        report = GameReport.objects.create(roi=self.pest, reporter=self.user, reason=GameReport.Reason.BAD_BOX)
        self.assertEqual(now(self.pest), "")
        report.status = GameReport.Status.CONFIRMED
        report.save()
        self.assertEqual(now(self.pest), "Pest: no validated photo yet")

    def test_without_what_goes_by_the_name_of_the_ai(self):
        """For Multi-validate: it stores the name people gave."""
        self.ai_says(self.nameless, self.duo)
        review_order.refresh()
        everything, by_ai = ImageAsset.objects.all(), self.nameless.image_asset_id
        self.assertIn(by_ai, review_order.explain([by_ai]))
        self.assertEqual(review_order.explain([by_ai], without_ai=True), {})
        self.assertTrue(review_order.because(everything, "pest").filter(pk=by_ai).exists())
        self.assertEqual([image.pk for image in review_order.because(everything, "pest", without_ai=True)], [self.pest.image_asset_id])
        self.assertEqual([image.pk for image in everything.order_by(*review_order.most_useful_first())][:4],
                         [roi.image_asset_id for roi in (self.gap, self.pest, self.nameless, self.common)])
        self.assertEqual([image.pk for image in everything.order_by(*review_order.most_useful_first(without_ai=True))][:3],
                         [roi.image_asset_id for roi in (self.gap, self.pest, self.common)])

    def test_a_species_with_enough_needs_no_reason_unless_it_is_a_pest(self):
        for n in range(ENOUGH):
            self.beetle(self.duo, "validated", depicts_specimen=f"D{n}")
        review_order.refresh()
        pest = self.pest.image_asset_id
        self.assertEqual(review_order.explain([pest]), {pest: f"Pest: {ENOUGH} validated specimens so far"})
        self.assertTrue(review_order.because(ImageAsset.objects.all(), "pest").filter(pk=pest).exists())
        KnowledgeFact.objects.all().delete()
        review_order.refresh()
        self.assertEqual(review_order.explain([pest]), {})
        self.assertEqual(review_order.explain([]), {})
