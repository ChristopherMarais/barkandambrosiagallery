"""
The beetles the gallery needs most, in Naming (game_useful.py): how many a batch has, who gets which, when it is the next
one's turn, and what the review says about them. The order itself has its own tests (test_review_order.py). All names
are made up but those of GameCase.
"""
import json
from collections import Counter
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import (access_switches, areas, game, game_grow, game_levels, game_relearn, game_scoring,
                                        game_tuning, game_useful, review_order)
from beetlesgallery.beetles_app.models import (Beetles, GameAnswer, GameReport, GameRound, KnowledgeFact, PlayerSkill,
                                               ReviewOrder, RoiDifficulty)
from beetlesgallery.beetles_app.test_game import AFFINIS, GameCase
from beetlesgallery.beetles_app.testing import make_taxon

BETUS = {"subfamily": "Scolytinae", "tribe": "Betini", "genus": "Betus", "species": "unus"}


class ShareTests(SimpleTestCase):
    def test_a_quarter_of_eight_is_always_two(self):
        self.assertEqual({game_useful.share_of(8, 0.25) for _ in range(50)}, {2})

    def test_a_small_batch_gets_its_part_on_average(self):
        for chance, got in ((0.0, 1), (0.24, 1), (0.25, 0), (0.99, 0)):
            with self.subTest(chance=chance), mock.patch("random.random", return_value=chance):
                self.assertEqual(game_useful.share_of(1, 0.25), got)
        with mock.patch("random.random", return_value=0.5):
            self.assertEqual([game_useful.share_of(n, 0.25) for n in (0, 4, 7, 9)], [0, 1, 2, 2])

    def test_none_and_all(self):
        self.assertEqual({game_useful.share_of(n, 0) for n in range(12)}, {0})
        self.assertEqual([game_useful.share_of(n, 1) for n in range(12)], list(range(12)))


class UsefulCase(GameCase):
    """Xyleborus has a validated photo of affinis and none of ferrugineus. Betus and Gammus have none at all."""

    def setUp(self):
        super().setUp()
        self.t_betus = make_taxon(scientific_name="Betus unus", **BETUS)
        self.t_gammus = make_taxon(subfamily="Scolytinae", tribe="Gammini", genus="Gammus", species="unus",
                                   scientific_name="Gammus unus")
        self.checked = self.roi(self.t_affinis)
        self.people = 0

    def wait(self, taxon, n=1, specimen=None, hard=None):
        """n beetles that nobody has validated, as their ids. hard: how hard they are to name, 0 to 1."""
        ids = {str(self.roi(taxon, validated=False).pk) for _ in range(n)}
        if specimen is not None:
            Beetles.objects.filter(pk__in=ids).update(depicts_specimen=specimen)
        if hard is not None:
            RoiDifficulty.objects.bulk_create(RoiDifficulty(roi_id=roi, model_difficulty=hard) for roi in ids)
        return ids

    def knows(self, genus="Xyleborus", proven=True, player=None, rank="species"):
        return PlayerSkill.objects.create(player=player or self.user, rank=rank, branch=genus, correct=10, judged=10, proven=proven)

    def pest(self, taxon, predicate="regulated_in"):
        KnowledgeFact.objects.create(fact_id=f"{taxon.pk}-{predicate}", subject=f"species:{taxon.valid_species_id}", section="places",
                                     predicate=predicate, label="Atlantis")

    def answer(self, roi, player=None, mode="classify", **fields):
        """An answer of this player, or of somebody new."""
        if player is None:
            self.people += 1
            player = get_user_model().objects.create_user(f"player{self.people}", password="pw")
        rnd = GameRound.objects.create(player=player, mode=mode, items=[], finished_at=timezone.now())
        return GameAnswer.objects.create(round=rnd, player=player, mode=mode, index=0, roi_id=roi, **fields)

    def pick(self, n=2, pool=None, player=None, target=0.5):
        """The items for n beetles to name, all of them from the order."""
        with override_settings(GAME_USEFUL_SHARE=1.0):
            return game_useful.pick(player or self.user, game.open_rois() if pool is None else pool, n, target)

    def picked(self, n=2, **kw):
        return {item["a"] for item in self.pick(n, **kw)}


class WhoGetsWhichTests(UsefulCase):
    def test_everybody_gets_the_beetles_of_a_genus_without_a_validated_photo(self):
        gaps = self.wait(self.t_betus) | self.wait(self.t_gammus)
        self.wait(self.t_affinis, 5)
        self.wait(self.t_ferr, 5)
        review_order.refresh()
        items = self.pick(8)
        self.assertEqual({item["a"] for item in items}, gaps)
        self.assertEqual([(item["b"], item["check"], item["useful"]) for item in items], [(None, False, {"why": "genus"})] * 2)

    def test_a_pest_and_a_rare_species_only_for_who_knows_the_genus(self):
        self.pest(self.t_ferr)
        pest, few = self.wait(self.t_ferr), self.wait(self.t_affinis)
        review_order.refresh()
        self.assertEqual(self.pick(8), [])
        self.knows()
        got = {item["a"]: item["useful"] for item in self.pick(8)}
        self.assertEqual(got, {pest.pop(): {"why": "none", "pest": True}, few.pop(): {"why": "few", "pest": False}})

    def test_who_knows_a_genus(self):
        self.knows("Xyleborus")
        self.knows("Ips", proven=False)   # all right, but only of a few of its species
        self.knows("Gammini", rank="genus")
        self.knows("Gammus", player=get_user_model().objects.create_user("other", password="pw"))
        self.assertEqual(game_useful.knows(self.user), {"Xyleborus"})

    def test_an_expert_only_gets_species_of_the_genera_they_know(self):
        self.roi(self.t_plat)
        self.knows("Xyleborus")
        ferr, plat = self.wait(self.t_ferr, 2), self.wait(self.t_plat, 2)
        review_order.refresh()
        self.assertEqual(self.picked(6), ferr)
        self.knows("Platypus")
        self.assertEqual(self.picked(6), ferr | plat)

    def test_an_expert_gets_as_many_of_each_kind_however_hard_they_are(self):
        self.knows()
        gaps, species = self.wait(self.t_betus, 8, hard=0.9), self.wait(self.t_ferr, 8, hard=0.1)
        review_order.refresh()
        for target in (0.0, 0.9) * 3:
            got = self.picked(4, target=target)
            self.assertEqual((len(got & gaps), len(got & species)), (2, 2))

    def test_of_the_first_ones_the_ones_at_the_players_level(self):
        self.knows()
        self.wait(self.t_betus, 20)
        self.wait(self.t_ferr, 20)
        review_order.refresh()
        with mock.patch.object(game, "_pick_near", side_effect=lambda ids, n, target: ids[:n]) as near:
            self.pick(4, target=0.7)
        self.assertEqual([(len(ids), n, target) for (ids, n, target), _ in near.call_args_list], [(12, 2, 0.7), (12, 2, 0.7)])

    def test_one_beetle_is_of_either_kind(self):
        self.knows()
        self.wait(self.t_betus, 3)
        self.wait(self.t_ferr, 3)
        review_order.refresh()
        self.assertEqual([len(self.pick(n)) for n in (1, 2, 3, 5)], [1, 2, 3, 5])
        self.assertEqual({self.pick(1)[0]["useful"]["why"] for _ in range(40)}, {"genus", "none"})

    def test_one_kind_fills_in_when_the_other_runs_short(self):
        self.knows()
        for one, many in ((self.t_betus, self.t_ferr), (self.t_ferr, self.t_betus)):
            Beetles.objects.filter(bbox_is_validated=False).delete()
            few, others = self.wait(one), self.wait(many, 6)
            review_order.refresh()
            got = self.picked(4)
            with self.subTest(one=one.scientific_name):
                self.assertEqual((len(got & few), len(got & others)), (1, 3))

    @override_settings(GAME_CANDIDATE_OVERSAMPLE=1)
    def test_the_most_useful_first(self):
        self.pest(self.t_ferr)
        self.knows()
        self.wait(self.t_affinis, 6)
        pests = self.wait(self.t_ferr, 2)
        review_order.refresh()
        self.assertEqual(self.picked(2), pests)

    def test_a_species_with_enough_photos_is_not_one_of_them(self):
        self.knows()
        self.wait(self.t_affinis, 3)
        review_order.refresh()
        self.assertEqual(len(self.pick(3)), 3)
        with mock.patch.object(review_order, "ENOUGH", 1):
            self.assertEqual(self.pick(3), [])

    def test_a_gap_is_one_also_for_who_knows_the_genus(self):
        """Its photos were validated when they became an expert, and are not any more."""
        self.knows("Betus")
        gaps = self.wait(self.t_betus, 4)
        review_order.refresh()
        for _ in range(8):
            items = self.pick(4)
            self.assertEqual({item["a"] for item in items}, gaps)
            self.assertEqual([item["useful"] for item in items], [{"why": "genus"}] * 4)

    def test_a_name_that_stops_at_the_genus_helps_only_with_the_genus(self):
        genus_only = make_taxon(subfamily="Scolytinae", tribe="Xyleborini", genus="Xyleborus", species="sp. undetermined",
                                scientific_name="Xyleborus sp. undetermined")
        self.knows()
        self.wait(genus_only, 3)
        review_order.refresh()
        self.assertEqual(ReviewOrder.objects.count(), 3)
        self.assertEqual(self.pick(3), [])

    def test_nothing_before_the_first_night(self):
        self.wait(self.t_betus, 3)
        self.assertEqual(self.pick(3), [])


class WhoseTurnTests(UsefulCase):
    def test_not_what_the_player_has_had(self):
        named, skipped, similar, new = (self.wait(self.t_betus).pop() for _ in range(4))
        review_order.refresh()
        self.answer(named, self.user, **BETUS)
        self.answer(skipped, self.user, skipped=True)
        self.answer(similar, self.user, mode="pair", pair_answer="genus")   # another game: they have not named it
        self.assertEqual(self.picked(4), {similar, new})

    def test_photos_of_one_specimen_are_one_beetle(self):
        top, side = self.wait(self.t_betus, specimen="S1 ").pop(), self.wait(self.t_betus, specimen="s1").pop()
        others = self.wait(self.t_betus, 2) | self.wait(self.t_betus, 2, specimen="")   # nobody wrote which these are
        review_order.refresh()
        got = self.picked(6)
        self.assertEqual((len(got), len(got & {top, side}), others <= got), (5, 1, True))

    def test_not_another_photo_of_a_specimen_the_player_has_had(self):
        top, side = self.wait(self.t_betus, specimen="S1 ").pop(), self.wait(self.t_betus, specimen="s1").pop()
        other = self.wait(self.t_betus, specimen="S2").pop()
        self.answer(top, self.user, **BETUS)
        left = {other}
        for unwritten in (None, ""):
            had, new = self.wait(self.t_betus, 2, specimen=unwritten)
            self.answer(had, self.user, **BETUS)
            left.add(new)
        review_order.refresh()
        self.assertEqual(self.picked(8), left)
        self.assertEqual(len(self.picked(8, player=self.staff) & {top, side}), 1)

    def test_not_another_photo_of_a_specimen_that_is_still_to_come(self):
        now, same = self.wait(self.t_betus, specimen="S2").pop(), self.wait(self.t_betus, specimen=" s2").pop()
        review_order.refresh()
        self.assertEqual(len(self.picked(2) & {now, same}), 1)
        GameRound.objects.create(player=self.user, mode="classify", items=[{"a": now, "b": None, "check": False}])
        self.assertEqual(self.picked(2), set())

    @override_settings(GAME_PEER_MAX_OTHERS=1)
    def test_after_enough_others_it_is_the_next_ones_turn(self):
        first, second = self.wait(self.t_betus).pop(), self.wait(self.t_gammus).pop()
        review_order.refresh()
        self.answer(first, **BETUS)
        self.assertEqual(self.picked(2), {first, second})
        self.answer(first, mode="pair", pair_answer="genus")   # not in Naming
        self.assertEqual(self.picked(2), {first, second})
        self.answer(first, skipped=True)                       # too hard for them: it must not stay on top
        self.assertEqual(self.picked(2), {second})

    @override_settings(GAME_PEER_MAX_OTHERS=1)
    def test_one_player_counts_once(self):
        first = self.wait(self.t_betus).pop()
        review_order.refresh()
        other = self.answer(first, skipped=True).player
        self.answer(first, other, **BETUS)
        self.assertEqual(self.picked(2), {first})

    @override_settings(GAME_PEER_MAX_OTHERS=1)
    def test_for_a_species_only_names_of_the_species_count(self):
        self.knows()
        roi = self.wait(self.t_ferr).pop()
        review_order.refresh()
        for _ in range(3):
            self.answer(roi, skipped=True)
            self.answer(roi, **dict(AFFINIS, species=""))
        self.assertEqual(self.picked(2), {roi})
        self.answer(roi, **AFFINIS)
        self.assertEqual(self.picked(2), {roi})
        self.answer(roi, **AFFINIS)
        self.assertEqual(self.picked(2), set())

    def test_not_what_is_still_to_come_in_an_open_batch(self):
        now, later = self.wait(self.t_betus).pop(), self.wait(self.t_betus).pop()
        review_order.refresh()
        rnd = GameRound.objects.create(player=self.user, mode="mixed", items=[{"a": now, "b": None, "check": False}])
        self.assertEqual(self.picked(2), {later})
        self.assertEqual(self.picked(2, player=self.staff), {now, later})
        rnd.finished_at = timezone.now()
        rnd.save(update_fields=["finished_at"])
        self.assertEqual(self.picked(2), {now, later})
        GameRound.objects.filter(pk=rnd.pk).update(finished_at=None, started_at=timezone.now() - timedelta(hours=13))
        self.assertEqual(self.picked(2), {now, later})   # left long ago: it never comes back

    def test_not_what_a_growing_batch_has_already(self):
        first, second = self.wait(self.t_betus).pop(), self.wait(self.t_betus).pop()
        review_order.refresh()
        token = game.avoiding.set(frozenset([first]))
        self.addCleanup(game.avoiding.reset, token)
        self.assertEqual(self.picked(2), {second})

    def test_only_beetles_in_the_players_focus(self):
        self.knows()
        betus, gammus, ferr = self.wait(self.t_betus), self.wait(self.t_gammus), self.wait(self.t_ferr)
        review_order.refresh()
        for focus, got in ((None, betus | gammus | ferr), (("tribe", "betini"), betus), (("genus", "Xyleborus"), ferr),
                           (("subfamily", "Scolytinae"), betus | gammus | ferr), (("genus", "Platypus"), set())):
            with self.subTest(focus=focus), mock.patch.object(game, "player_focus", return_value=focus):
                self.assertEqual(self.picked(4, pool=game._focused_open(game.open_rois(), focus)), got)

    def test_it_goes_on_down_the_order_when_the_top_is_used_up(self):
        first, last = self.wait(self.t_betus, 9), self.wait(self.t_gammus, 3)
        review_order.refresh()
        for roi in first:
            self.answer(roi, self.user, **BETUS)
        for look in (1, 2, 5, 12, 300):
            with self.subTest(look=look), mock.patch.object(game_useful, "LOOK", look):
                self.assertEqual(self.picked(4), last)

    def test_not_what_changed_since_last_night(self):
        validated, renamed, flagged, deleted, still = (self.wait(self.t_betus).pop() for _ in range(5))
        review_order.refresh()
        Beetles.objects.filter(pk=validated).update(bbox_is_validated=True)
        Beetles.objects.filter(pk=renamed).update(taxon=self.t_affinis)
        GameReport.objects.create(roi_id=flagged, reporter=self.user, reason=GameReport.Reason.BAD_BOX)
        Beetles.objects.filter(pk=deleted).update(is_deleted=True)
        self.assertEqual(self.picked(5), {still})


@override_settings(GAME_CHECK_RATIO_NEW=0.2)
class BatchTests(UsefulCase):
    """A batch of 10: 2 checked beetles, 8 to name."""

    def setUp(self):
        super().setUp()
        for taxon in (self.t_affinis, self.t_plat) * 3:
            self.roi(taxon)
        self.gaps = self.wait(self.t_betus, 12)
        self.others = self.wait(self.t_affinis, 12)
        review_order.refresh()

    def batch(self, size=10):
        items = game.build_classify_items(self.user, size)
        self.assertEqual(max(Counter(item["a"] for item in items).values()), 1)
        return items

    def test_two_of_ten(self):
        for _ in range(5):
            items = self.batch()
            self.assertEqual(Counter("check" if item["check"] else "useful" in item for item in items),
                             {"check": 2, True: 2, False: 6})
            self.assertLessEqual({item["a"] for item in items if "useful" in item}, self.gaps)

    def test_the_others_are_picked_as_before(self):
        named = sorted(self.others)[:6]
        for roi in named:
            self.answer(roi, **AFFINIS)
        items = self.batch()
        self.assertEqual(sum("useful" in item for item in items), 2)
        self.assertGreaterEqual(sum(item["a"] in named for item in items), 4)   # half of the 8 are second opinions, as before

    def test_a_second_opinion_is_never_on_a_beetle_that_is_in_the_batch_already(self):
        Beetles.objects.filter(pk__in=self.others).delete()
        few = sorted(self.gaps)[:3]
        Beetles.objects.filter(pk__in=self.gaps.difference(few)).delete()
        for roi in few:
            self.answer(roi, **BETUS)   # named by one other: it could come both ways
        for _ in range(5):
            self.assertEqual({item["a"] for item in self.batch() if not item["check"]}, set(few))

    def test_nor_on_another_photo_of_its_specimen(self):
        Beetles.objects.filter(pk__in=self.others).delete()
        Beetles.objects.filter(pk__in=self.gaps).update(depicts_specimen="S1")
        for roi in sorted(self.gaps)[:6]:
            self.answer(roi, **BETUS)
        for _ in range(5):
            self.assertEqual([item["useful"] for item in self.batch() if not item["check"]], [{"why": "genus"}])

    def test_the_ones_others_named_count_as_second_opinions(self):
        def beside(roi_ids):
            for roi in roi_ids:
                self.answer(roi, **AFFINIS)
            with mock.patch.object(game_relearn, "identification_open", return_value=[]) as rest:
                game.build_classify_items(self.user, 10)
            return rest.call_args.args[1]
        self.assertEqual(beside(sorted(self.others)[:6]), 2)   # 2 useful ones, 4 second opinions and 2 others
        self.assertEqual(beside(self.gaps), 4)                 # the 2 useful ones are second opinions: 2 more, and 4 others

    @override_settings(GAME_USEFUL_SHARE=0)
    def test_it_can_be_turned_off(self):
        self.assertFalse(any("useful" in item for item in self.batch()))

    @override_settings(GAME_USEFUL_SHARE=1.0, GAME_PEER_SHARE=1.0)
    def test_the_shares_never_make_a_batch_too_long(self):
        for roi in self.others:
            self.answer(roi, **AFFINIS)
        self.assertEqual(len(self.batch()), 10)

    @override_settings(GAME_USEFUL_SHARE=1.0)
    @mock.patch.object(game, "build_pair_items", return_value=[])
    @mock.patch.object(game_levels, "pair_share", return_value=0.5)
    def test_when_another_game_runs_short_naming_fills_in_with_other_beetles(self, *_):
        growing = set(sorted(self.gaps)[:4])   # in the batch already
        token = game.avoiding.set(frozenset(growing))
        self.addCleanup(game.avoiding.reset, token)
        for _ in range(8):
            items = game._mix(self.user, 5, ["pair", "classify"], 10)
            self.assertEqual(len({item["a"] for item in items} - growing), 10)

    def test_without_an_order_the_batch_is_as_long(self):
        ReviewOrder.objects.all().delete()
        items = self.batch()
        self.assertEqual((len(items), sum("useful" in item for item in items)), (10, 0))

    def test_the_setting_is_on_the_scoring_page(self):
        setting = game_tuning.TUNABLES["GAME_USEFUL_SHARE"]
        self.assertEqual((setting["default"], setting["min"], setting["max"]), (0.25, 0, 1))

    @override_settings(GAME_USEFUL_SHARE=1.0, GAME_ROUND_SIZE=4, GAME_FIRST_ITEMS=2, GAME_RECOMPUTE_IN_BACKGROUND=True)
    def test_a_player_never_gets_one_of_them_twice(self):
        """Over batches that start small, grow, and are built while the one before is still being played."""
        self.client.force_login(self.user)
        self.unlock_mode("classify")
        had, useful = Counter(), set()
        with mock.patch("beetlesgallery.beetles_app.game_grow.grow_later"):
            data = self.post("game_start", {"mode": "classify"}).json()
            rnd, item = GameRound.objects.get(id=data["round"]), data["item"]
            for _ in range(20):
                game_grow.grow(rnd)
                self.client.get(reverse("game_upcoming", args=[rnd.id]), {"index": item["index"]})
                shown = rnd.items[item["index"]]
                had[shown["a"]] += 1
                useful |= {shown["a"]} if "useful" in shown else set()
                data = self.post("game_answer", dict(AFFINIS, index=item["index"]), rnd.id).json()
                if "item" not in data:
                    break
                item = data["item"]
                rnd = GameRound.objects.get(id=data.get("round") or rnd.id)
        self.assertLessEqual(useful, self.gaps)
        self.assertGreaterEqual(len(useful), 8)   # of the 12: ten or more of the 20 were to be named
        self.assertEqual(max(had[roi] for roi in self.gaps), 1)


class WhyTests(UsefulCase):
    def play_item(self, roi, useful=None, body=None):
        """Answer one hand-made item. Returns its round and the review."""
        item = {"a": str(roi), "b": None, "check": False}
        rnd = GameRound.objects.create(player=self.user, mode="classify", items=[dict(item, useful=useful) if useful else item])
        self.client.force_login(self.user)
        response = self.post("game_answer", dict(body or AFFINIS, index=0), rnd.id)
        self.assertEqual(response.status_code, 200, response.content)
        return rnd, response.json()["review"]

    def back(self, rnd):
        return self.client.get(reverse("game_past_review", args=[rnd.id, 0])).json()["review"]

    def test_in_words(self):
        cases = [
            ({"why": "genus"}, "This could be the first checked photo of its genus."),
            ({"why": "none", "pest": False}, "This could be the first checked photo of its species."),
            ({"why": "few", "pest": False}, "This could be a species with few checked photos."),
            ({"why": "none", "pest": True}, "This could be a pest without a checked photo."),
            ({"why": "few", "pest": True}, "This could be a pest with few checked photos."),
            (None, ""),
            ({"why": "from an older batch"}, ""),
        ]
        for mark, text in cases:
            with self.subTest(mark=mark):
                self.assertEqual(game_useful.why(self.user, {"a": "x", "useful": mark} if mark else {"a": "x"}), text)

    def test_the_mark_of_a_beetle_in_the_order(self):
        self.pest(self.t_ferr, "intercepted_in")
        self.wait(self.t_betus)
        self.wait(self.t_ferr)
        self.wait(self.t_affinis)
        review_order.refresh()
        marks = {row.species: game_useful._mark(row) for row in ReviewOrder.objects.all()}
        self.assertEqual(marks, {"Betus unus": {"why": "genus"}, "Xyleborus affinis": {"why": "few", "pest": False},
                                 "Xyleborus ferrugineus": {"why": "none", "pest": False}})   # only stopped at a border: no pest

    def test_pest_is_a_fact_so_only_for_who_may_read_the_facts(self):
        item = {"a": "x", "useful": {"why": "few", "pest": True}}
        access_switches.set_person(self.user, {areas.TAXONOMY_BROWSE: access_switches.TAKEN}, self.superuser, access_switches.ACCOUNT)
        self.assertEqual(game_useful.why(self.user, item), "This could be a species with few checked photos.")
        self.assertIn("pest", game_useful.why(self.staff, item))

    def test_the_review_says_it_after_the_answer_and_again_on_back(self):
        roi = self.wait(self.t_betus).pop()
        rnd, review = self.play_item(roi, {"why": "genus"})
        self.assertEqual(review["classify"]["why"], "This could be the first checked photo of its genus.")
        self.assertEqual(self.back(rnd)["classify"]["why"], review["classify"]["why"])

    def test_a_beetle_picked_as_before_has_no_reason(self):
        self.assertEqual(self.play_item(self.wait(self.t_betus).pop())[1]["classify"]["why"], "")

    def test_not_after_a_skip(self):
        rnd, review = self.play_item(self.wait(self.t_betus).pop(), {"why": "genus"}, {"skipped": True})
        self.assertNotIn("checked photo", json.dumps([review, self.back(rnd)]))

    def test_not_once_the_beetle_is_checked(self):
        roi = self.wait(self.t_betus).pop()
        rnd, _ = self.play_item(roi, {"why": "genus"}, BETUS)
        Beetles.objects.filter(pk=roi).update(bbox_is_validated=True)
        game_scoring.recompute([self.user.pk])
        review = self.back(rnd)
        self.assertEqual(review["classify"]["truth"]["name"], "Betus unus")
        self.assertNotIn("first checked photo", json.dumps(review))

    def test_nothing_is_said_before_the_answer(self):
        self.wait(self.t_betus, 3)
        review_order.refresh()
        with override_settings(GAME_USEFUL_SHARE=1.0, GAME_CHECK_RATIO_NEW=0.2, GAME_ROUND_SIZE=3):
            self.client.force_login(self.user)
            self.unlock_mode("classify")
            response = self.post("game_start", {"mode": "classify"})
        rnd = GameRound.objects.get(id=response.json()["round"])
        self.assertTrue(any("useful" in item for item in rnd.items))
        for told in ("useful", "checked photo", "genus without", "Betus"):
            self.assertNotIn(told, response.content.decode())

    def test_the_page_shows_the_line(self):
        self.client.force_login(self.user)
        page = self.client.get(reverse("game_play", args=["mixed"])).content.decode()
        self.assertIn('node("p", "rv-line", r.classify.why)', page)
        self.assertRegex(page, r"\.\.\.voted,\s+\.\.\.why\s+\);")
