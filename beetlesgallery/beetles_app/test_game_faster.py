"""
The game answers faster, and nothing about its results changed. What a player was shown is asked of the database in a
few short questions, however many photos a specimen has, and kept per specimen (game.Specimen); a batch's grids read the
beetles they choose from once; the links of the names on a review come from the rows that can hold these names.

What a player was shown is compared here with the rule itself, written out in plain Python over the same made-up answers
(HistoryCase.rule).
"""
import random
import uuid
from collections import defaultdict
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.db.models import JSONField, Value
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from beetlesgallery.beetles_app import game, game_ai_calls, game_grow, game_levels, game_relearn, game_views, game_warm
from beetlesgallery.beetles_app.game import Specimen
from beetlesgallery.beetles_app.models import Beetles, GameAnswer, GameRound, Taxon
from beetlesgallery.beetles_app.taxon_links import resolve_rank_urls, taxon_url
from beetlesgallery.beetles_app.test_game import AFFINIS, GameCase
from beetlesgallery.beetles_app.test_grid_builders import GridCase, at
from beetlesgallery.beetles_app.testing import make_beetle, make_image

NULL = Value(None, JSONField())   # null inside the JSON column, which isn't the same as an empty list
MOMENT = timedelta(microseconds=1)
GAMES = ("classify", "pair", "odd", "select")
# Specimens as they are typed in: three photos of one, two of another, one with a tab (only spaces are left out), and
# photos that stand alone because nobody noted their specimen
NAMES = ("SPEC-1", " spec-1  ", "Spec-1", "SPEC-2", "spec-2 ", "\tSPEC-2", "", "   ", None, None)


class Answers:
    """Photos of specimens and answers about them, for a GameCase."""

    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.names = {}   # photo id: the name of its specimen as it is compared, None for a photo that stands alone

    def name(self, beetles, names):
        for beetle, name in zip(beetles, names):
            Beetles.objects.filter(pk=beetle.pk).update(depicts_specimen=name)
            beetle.depicts_specimen = name
            self.names[beetle.id] = (name or "").strip(" ").lower() or None
        return beetles

    def photos(self, *names):
        return self.name([self.roi(self.t_affinis) for _ in names], names)

    def answer(self, roi, mode="classify", ago=timedelta(days=1), player=None, **fields):
        player = player or self.user
        rnd = GameRound.objects.create(player=player, mode=mode, items=[])
        answer = GameAnswer.objects.create(round=rnd, player=player, mode=mode, index=0, roi=roi, **fields)
        answer.answered_at = self.now - ago
        GameAnswer.objects.filter(pk=answer.pk).update(answered_at=answer.answered_at)
        cache.clear()   # the history is kept by the number and the last moment of a player's answers (game.per_history)
        return answer

    def photos_of(self, held):
        """The photos that a set of ids and Specimens stands for."""
        return {i for i, name in self.names.items() if i in held or (name and Specimen(name) in held)}


@override_settings(GAME_EXPERTISE_RECALL_DAYS=30)
class HistoryCase(Answers, GameCase):
    def rule(self, since=None, until=None, exclude=None):
        """{photo id: {"at", "modes", "seen"}}: what this player was shown (game.reveals), worked out answer by answer."""
        showings = defaultdict(set)   # a specimen's name, or the id of a photo that stands alone: (moment, game)
        for a in GameAnswer.objects.filter(player=self.user):
            if a.pk == exclude or (since and a.answered_at < since) or (until and a.answered_at > until):
                continue
            shown = {a.roi_id} if a.is_check else set()
            if a.mode in ("pair", "odd") and a.roi_b_id:
                shown.add(a.roi_b_id)
            if a.mode in ("odd", "select") and (not a.skipped or a.grid_rank == "species"):
                shown |= {uuid.UUID(t) for t in a.tiles or []}
            for i in shown:
                showings[self.names[i] or i].add((a.answered_at, a.mode))
        found = {i: showings[name or i] for i, name in self.names.items() if (name or i) in showings}
        return {i: {"at": max(when for when, _ in some), "modes": {mode for _, mode in some},
                    "seen": len({when for when, _ in some})} for i, some in found.items()}

    def spread(self, shown):
        """What reveals() holds, photo by photo."""
        return {i: shown[Specimen(name) if name else i] for i, name in self.names.items()
                if (Specimen(name) if name else i) in shown}


class WhatAnAnswerShowsTests(HistoryCase):
    # what it is, its game, its fields, and which of its beetles it showed the names of: the one asked about (a), the
    # second one (b), the tiles (t)
    KINDS = [
        ("a scored beetle", "classify", {"is_check": True}, "a"),
        ("a scored beetle, skipped", "classify", {"is_check": True, "skipped": True}, "a"),
        ("a mistake shown again", "classify", {"is_check": True, "is_retry": True}, "a"),
        ("a beetle nobody has validated", "classify", {}, ""),
        ("the validated partner of a pair", "pair", {"roi_b": True}, "b"),
        ("both beetles of a scored pair", "pair", {"roi_b": True, "is_check": True}, "ab"),
        ("a pair, skipped", "pair", {"roi_b": True, "skipped": True}, "b"),
        ("a second beetle in another game", "classify", {"roi_b": True}, ""),
        ("an Odd One Out", "odd", {"roi_b": True, "tiles": True, "grid_rank": "genus"}, "bt"),
        ("an Odd One Out, scored", "odd", {"tiles": True, "grid_rank": "tribe", "is_check": True}, "at"),
        ("an Odd One Out, skipped", "odd", {"roi_b": True, "tiles": True, "grid_rank": "genus", "skipped": True}, "b"),
        ("an Odd One Out at species, skipped", "odd", {"tiles": True, "grid_rank": "species", "skipped": True}, "t"),
        ("a Find Them All", "select", {"tiles": True, "grid_rank": "genus"}, "t"),
        ("a Find Them All with a second beetle", "select", {"roi_b": True, "tiles": True}, "t"),
        ("a Find Them All, skipped", "select", {"tiles": True, "grid_rank": "genus", "skipped": True}, ""),
        ("a Find Them All at species, skipped", "select", {"tiles": True, "grid_rank": "species", "skipped": True}, "t"),
        ("a grid without tiles", "select", {"tiles": []}, ""),
        ("a grid with null for its tiles", "odd", {"roi_b": True, "tiles": NULL}, "b"),
        ("tiles in another game", "pair", {"tiles": True}, ""),
    ]

    def test_each_kind_of_answer(self):
        for what, mode, fields, shows in self.KINDS:
            with self.subTest(what):
                a, b, *tiles = photos = self.photos(*[None] * 5)
                fields = dict(fields, **{"roi_b": b} if "roi_b" in fields else {},
                              **{"tiles": [str(t.id) for t in tiles]} if fields.get("tiles") is True else {})
                self.answer(a, mode, **fields)
                want = {i for letter, some in (("a", [a]), ("b", [b]), ("t", tiles)) if letter in shows
                        for i in (x.id for x in some)}
                ids = [p.id for p in photos]
                self.assertEqual({i for i in ids if game.was_shown(self.user, [i])}, want)
                self.assertEqual(game.seen_recently_ids(self.user, ids), want)
                self.assertEqual(set(game.reveals(self.user)) & set(ids), want)

    def test_one_photo_stands_for_every_photo_of_its_specimen(self):
        photos = self.photos(*NAMES)
        for shown in photos:
            GameAnswer.objects.all().delete()
            self.answer(shown, is_check=True)
            name = self.names[shown.id]
            alike = {i for i, other in self.names.items() if other == name} if name else {shown.id}
            with self.subTest(depicts_specimen=shown.id and name):
                self.assertEqual(game.seen_recently_ids(self.user, list(self.names)), alike)
                self.assertEqual({i for i in self.names if game.was_shown(self.user, [i])}, alike)
                self.assertEqual(self.photos_of(game.reveals(self.user)), alike)
                self.assertEqual(game.same_specimen([shown.id]), alike)
                self.assertEqual(game.same_specimen_text([str(shown.id)]), {str(i) for i in alike})
        self.assertEqual([len({i for i, n in self.names.items() if n == name}) for name in ("spec-1", "spec-2")], [3, 2])

    def test_only_this_player_s_answers_count(self):
        roi, = self.photos("SPEC-1")
        self.answer(roi, is_check=True, player=get_user_model().objects.create_user("faster-other", password="x"))
        self.assertFalse(game.was_shown(self.user, [roi.id]))
        self.assertEqual((game.seen_recently_ids(self.user, [roi.id]), game.reveals(self.user)), (set(), {}))

    def test_the_first_and_the_last_moment_count(self):
        roi, = self.photos("SPEC-1")
        answer = self.answer(roi, is_check=True)
        when, days = answer.answered_at, timedelta(days=30)
        for since, counts in ((None, True), (when - MOMENT, True), (when, True), (when + MOMENT, False)):
            self.assertEqual(game.was_shown(self.user, [roi.id], since=since), counts, since)
        for now, counts in ((when - MOMENT, False), (when, True), (when + days, True), (when + days + MOMENT, False)):
            self.assertEqual(game.seen_recently_ids(self.user, [roi.id], now=now), {roi.id} if counts else set(), now)
        # without the answer being reviewed, but with any other
        self.assertEqual(game.seen_recently_ids(self.user, [roi.id], now=when, exclude=answer.pk), set())
        self.assertEqual(game.seen_recently_ids(self.user, [roi.id], now=when, exclude=uuid.uuid4()), {roi.id})

    def test_nothing_asked_nothing_found(self):
        with self.assertNumQueries(0):
            self.assertIs(game.was_shown(self.user, []), False)
            self.assertEqual(game.seen_recently_ids(self.user, [None, ""]), set())
            self.assertEqual(game.same_specimen_text([]), set())
            self.assertEqual(game.showings(self.user, {}), {})


class HistoriesTests(HistoryCase):
    """Made-up histories with every kind of answer in them, against the rule."""

    def any_answer(self, dice, beetles, others):
        tiles = [str(i) for i in dice.sample(list(self.names), 4)]
        # a few moments only, so that several answers have the same one: those count as one showing
        self.answer(dice.choice(beetles), dice.choice(GAMES), timedelta(days=dice.randrange(45)),
                    player=dice.choice(others), roi_b=dice.choice((None, *beetles)),
                    tiles=dice.choice((tiles, tiles, [], NULL)), grid_rank=dice.choice(("", "genus", "species")),
                    is_check=dice.random() < 0.3, skipped=dice.random() < 0.4, is_retry=dice.random() < 0.2)

    def test_every_question_gives_what_the_rule_gives(self):
        beetles = self.photos(*NAMES * 3)
        beetles[0].delete()   # taken down: its row stays, and it still counts
        gone = self.photos(None)[0].id   # one whose row is gone: the grids that showed it still have its id
        Beetles.objects.filter(id=gone).delete()
        players = [self.user, self.user, get_user_model().objects.create_user("faster-other", password="x")]
        dice, asked = random.Random(2026), defaultdict(set)
        for history in range(6):
            GameAnswer.objects.all().delete()
            for _ in range(dice.choice((3, 12, 25))):
                self.any_answer(dice, beetles, players)
            with self.subTest(history=history):
                rule, shown = self.rule(), game.reveals(self.user)
                self.assertEqual(self.spread(shown), rule)
                self.assertLessEqual(set(shown), {Specimen(name) if name else i for i, name in self.names.items()})
                self.assertEqual(game.revealed_ids(self.user), set(rule) - {gone})
                self.assertEqual(game.showings(self.user, dict.fromkeys(self.names)), {i: rule.get(i) for i in self.names})
                self.assertEqual(
                    self.photos_of(game.held_back_ids(self.user, now=self.now)),
                    {i for i, e in rule.items() if self.now < e["at"] + game.seen_again_after(e["seen"])})
                for mode in GAMES:
                    self.assertEqual(self.photos_of(game.shown_in(shown, mode)),
                                     {i for i, e in rule.items() if mode in e["modes"]})
                for days in (0, 9, 33):
                    moment = self.now - timedelta(days=days)
                    left_out = dice.choice(list(GameAnswer.objects.values_list("pk", flat=True)))
                    recent = set(self.rule(since=moment - timedelta(days=30), until=moment, exclude=left_out))
                    self.assertEqual(
                        game.seen_recently_ids(self.user, list(self.names), now=moment, exclude=left_out), recent)
                    since = set(self.rule(since=moment))
                    self.assertEqual({i for i in self.names if game.was_shown(self.user, [i], since=moment)}, since)
                    some = dice.sample(list(self.names), 4)
                    self.assertEqual(game.was_shown(self.user, some, since=moment), not since.isdisjoint(some))
                    asked["recent"].add(len(recent))
                    asked["since"].add(len(since))
        self.assertTrue(all(len(sizes) > 5 for sizes in asked.values()), asked)   # they do differ

    def test_kept_between_requests_as_it_was(self):
        named, alone = self.photos("SPEC-1", None)
        self.answer(named, is_check=True)
        self.answer(alone, is_check=True)
        first = game.reveals(self.user)
        self.assertEqual(set(first), {Specimen("spec-1"), alone.id})
        with mock.patch.object(game, "_reveals", side_effect=AssertionError("worked out again")):
            self.assertEqual(game.reveals(self.user), first)

    def test_a_mistake_waits_from_the_last_time_any_photo_of_its_specimen_was_shown(self):
        missed, again = self.photos("SPEC-1", " spec-1")
        ranks = {f"correct_{rank}": True for rank in game.RANKS}
        self.answer(missed, is_check=True, **{**ranks, "correct_species": False})
        self.assertEqual(set(game_relearn.due(self.user, self.now)), {missed.id})
        self.answer(again, ago=timedelta(minutes=10), is_check=True, **ranks)   # the second time: 3 hours from then
        self.assertEqual(set(game_relearn.due(self.user, self.now + timedelta(minutes=169))), set())
        self.assertEqual(set(game_relearn.due(self.user, self.now + timedelta(minutes=171))), {missed.id})


class ShortQuestionsTests(HistoryCase):
    """The questions stay as few and as short whether a specimen has two photos or hundreds."""

    MANY = 300

    def setUp(self):
        super().setUp()
        self.few = self.photos("SPEC-1", "SPEC-1")
        taxon, image = self.t_affinis, make_image(image_file="originals/aa/bb/test.jpg")
        self.many = Beetles.objects.bulk_create(
            Beetles(image_asset=image, taxon=taxon, depicts_valid_name_id=taxon.valid_species_id,
                    depicts_specimen="SPEC-2") for _ in range(self.MANY))

    def asked(self, ask):
        """The lengths of the questions that this asks the database."""
        with CaptureQueriesContext(connection) as queries:
            ask()
        return [len(q["sql"]) for q in queries]

    def test_what_was_shown(self):
        for photos in (self.few, self.many):
            self.answer(photos[0], is_check=True)
            self.answer(photos[1], "select", tiles=[str(photos[1].id)])
        for what, ask, most in (
            ("was_shown", lambda photos: game.was_shown(self.user, [photos[1].id], since=self.now), 1),
            ("seen_recently_ids", lambda photos: game.seen_recently_ids(self.user, [p.id for p in photos[:2]]), 1),
            ("showings", lambda photos: game.showings(self.user, {photos[1].id: None}), 2),
            ("among", lambda photos: Beetles.objects.exclude(
                game.among({Specimen(photos[0].depicts_specimen.lower())})).exists(), 1),
        ):
            with self.subTest(what):
                game.reveals(self.user)   # kept from here on
                few, many = self.asked(lambda: ask(self.few)), self.asked(lambda: ask(self.many))
                self.assertEqual(many, few)
                self.assertLessEqual(len(many), most + 1)   # and the one that asks whether the history changed
                self.assertLess(max(many), 3000)

    def test_the_whole_history(self):
        for photo in self.many[:20]:
            self.answer(photo, is_check=True)
            self.answer(photo, "select", tiles=[str(p.id) for p in self.many[20:45]])
        lengths = self.asked(lambda: game._reveals(self.user))
        self.assertEqual(len(lengths), 1)
        self.assertLess(lengths[0], 3000)
        self.assertEqual({k: v["seen"] for k, v in game._reveals(self.user).items()}, {Specimen("spec-2"): 1})

    def test_an_answer_about_such_a_specimen(self):
        self.answer(self.many[0], is_check=True)
        Beetles.objects.filter(pk=self.many[1].pk).update(
            bbox_x=0.1, bbox_y=0.1, bbox_width=0.2, bbox_height=0.2, bbox_is_validated=True)
        self.client.force_login(self.user)
        rnd = GameRound.objects.create(player=self.user, mode="classify",
                                       items=[{"a": str(self.many[1].id), "b": None, "check": True}])
        with CaptureQueriesContext(connection) as queries:
            res = self.post("game_answer", dict(AFFINIS, index=0), rnd.id)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(GameAnswer.objects.get(round=rnd).seen_before)
        self.assertLess(max(len(q["sql"]) for q in queries), 60 * self.MANY)


class AmongTests(Answers, GameCase):
    def test_ids_and_specimens_in_filter_and_exclude(self):
        photos = self.photos(*NAMES)
        everyone = set(self.names)
        alone = [p.id for p in photos if not self.names[p.id]]
        for held in (
            {Specimen("spec-1")}, {Specimen("spec-1"), Specimen("spec-2")}, {alone[0]}, {str(alone[0]), alone[1]},
            {Specimen("spec-2"), alone[0], str(alone[1])}, {Specimen("no such specimen"), uuid.uuid4()}, set(),
        ):
            for more in (set(), {uuid.uuid4() for _ in range(game.ARRAY_FROM)}):   # a long list goes as one array
                with self.subTest(held=len(held), more=len(more)):
                    want = self.photos_of({uuid.UUID(i) if isinstance(i, str) else i for i in held})
                    found = Beetles.objects.filter(id__in=everyone)
                    self.assertEqual(set(found.filter(game.among(held | more)).values_list("id", flat=True)), want)
                    # and none of the others is lost: a photo whose specimen nobody noted is never one of these
                    self.assertEqual(set(found.exclude(game.among(held | more)).values_list("id", flat=True)), everyone - want)

    def test_a_long_list_is_one_parameter(self):
        ids = [uuid.uuid4() for _ in range(5000)]
        _, params = Beetles.objects.filter(game.among(ids)).values("id").query.sql_with_params()
        self.assertEqual(len(params), 1)


class GridAnswers(Answers, GridCase):
    """Validated beetles of Xyleborus affinis, the first few of them photos of known specimens."""

    def setUp(self):
        super().setUp()
        self.affinis = self.name(self.known["affinis"], NAMES)
        self.left_out = {Specimen("spec-1"), self.affinis[7].id, self.affinis[20].id}
        self.left = {b.id for b in self.affinis} - {b.id for b in self.affinis[:3]} - {self.affinis[7].id, self.affinis[20].id}


class ChoosingTests(GridAnswers):
    def test_the_validated_beetles_without_the_ones_to_avoid(self):
        pool, of_species = game._Pool(game.check_rois()), game._in_group("species", "Xyleborus affinis")
        self.assertEqual(set(pool.random_ids(of_species, 1000, self.left_out)), self.left)
        token = game.avoiding.set(frozenset({str(self.affinis[21].id)}))   # and the ones a growing batch has already
        try:
            self.assertEqual(set(pool.random_ids(of_species, 1000, self.left_out)), self.left - {self.affinis[21].id})
        finally:
            game.avoiding.reset(token)

    def test_by_the_same_walk_as_the_database(self):
        pool, of_species = game._Pool(game.check_rois()), game._in_group("species", "Xyleborus affinis")
        by_query = game.check_rois().filter(game.rank_q("species", "Xyleborus affinis")).exclude(game.among(self.left_out))
        for _ in range(8):
            with mock.patch.object(game.uuid, "uuid4", return_value=uuid.uuid4()):
                self.assertEqual(set(pool.random_ids(of_species, 7, self.left_out)), set(game._random_ids(by_query, 7)))

    def test_ibbi_ai_s_beetles_without_the_ones_to_avoid(self):
        opens = [b for beetles in self.unknown.values() for b in beetles]
        self.name(opens, NAMES)
        for beetle in opens:
            self.predict(beetle, 0.95)
        game_ai_calls.refresh()
        avoid = {Specimen("spec-1"), opens[6].id, str(opens[8].id)}   # some of them as text (game.avoiding)
        want = {b.id for b in opens if b.taxon.subfamily == "Scolytinae"} - {b.id for b in (*opens[:3], opens[6], opens[8])}
        self.assertEqual(len(want), 5)
        read = game._Pools(self.user).opens
        self.assertEqual(read, {str(b.id): self.names.get(b.id) or "" for b in opens})
        for pool in (read, game.open_rois()):
            self.assertEqual(set(game_ai_calls.draw(pool, "subfamily", "Scolytinae", 0.9, 1.01, 1000, avoid)), want)
        # the same ones from the same place, a few at a time
        for seed in range(8):
            random.seed(seed)
            by_query = game_ai_calls.draw(game.open_rois(), "subfamily", "Scolytinae", 0.9, 1.01, 2, avoid)
            random.seed(seed)
            self.assertEqual(game_ai_calls.draw(read, "subfamily", "Scolytinae", 0.9, 1.01, 2, avoid), by_query)

    def test_no_beetles_to_choose_from(self):
        Beetles.objects.filter(id__in=[b.id for beetles in self.unknown.values() for b in beetles]).delete()
        self.assertEqual(game._Pools(self.user).opens, {})

    def test_a_grid_is_tried_again_only_when_other_beetles_could_come(self):
        def goes(avoid=()):
            grids = game._Grids("odd", self.user, avoid)
            with mock.patch.object(grids, "build", return_value=None) as build:
                self.assertIsNone(grids.item())
            return build.call_count

        one, two, three = (b.id for b in self.affinis[:3])   # photos of one specimen
        self.assertEqual(goes(), 1)
        self.answer(self.affinis[0], "select", is_check=True)   # shown in another game only
        self.assertEqual(goes(), 1)
        self.answer(self.affinis[1], "odd", ago=timedelta(hours=9), is_check=True)   # and in this one
        self.assertEqual(goes(), 2)   # without the beetles shown in this game first, then with them
        self.assertEqual(goes({one, two}), 2)
        self.assertEqual(goes({one, two, three}), 1)   # none of its photos could come
        self.answer(self.affinis[7], "odd", is_check=True)   # a photo that stands alone
        self.assertEqual(goes({one, two, three}), 2)
        grids = game._Grids("odd", self.user, {one, two, three})
        with self.assertNumQueries(0):   # known without asking the database
            self.assertTrue(grids.some_later)
        self.assertEqual(goes({one, two, three, self.affinis[7].id}), 1)

    def test_each_go_s_beetles_to_avoid(self):
        self.answer(self.affinis[0], "odd", is_check=True)
        grids, tried = game._Grids("odd", self.user, {self.affinis[7].id}), []
        with mock.patch.object(grids, "build", side_effect=lambda: tried.append(set(grids.avoid))):
            grids.item()
        self.assertEqual(tried, [{self.affinis[7].id, Specimen("spec-1")}, {self.affinis[7].id}])


class ReadOnceTests(GridAnswers):
    """The beetles to choose from are read once for a batch, and again for the next one."""

    def test_once_for_a_batch_of_both_grid_games(self):
        self.addCleanup(random.setstate, random.getstate())
        random.seed(7)   # a mix of both
        shares = mock.patch.object(game_levels, "game_shares", return_value={"odd": 0.5, "select": 0.5})
        for _ in range(2):
            with shares, mock.patch.object(game, "_Pools", wraps=game._Pools) as read:
                items, _ = game.batch_items(self.user, "mixed", size=8)
            self.assertEqual({item["mode"] for item in items}, {"odd", "select"})
            self.assertEqual(read.call_count, 1)
            self.assertIsNone(game.grid_pools.get())   # nothing is kept for the next batch

    def test_a_beetle_validated_since_is_in_the_next_batch_s(self):
        def read():
            with game.shared_pools():
                grids = [game._Grids(mode, self.user) for mode in ("odd", "select")]
                self.assertIs(grids[0].pools, grids[1].pools)
                self.assertIs(grids[0].checks, grids[1].checks)
                return {roi for roi, *_ in grids[0].checks._load()}, set(grids[0].pools.opens)

        beetle = self.unknown["affinis"][0]
        checks, opens = read()
        self.assertTrue(str(beetle.id) in opens and str(beetle.id) not in checks)
        Beetles.objects.filter(pk=beetle.pk).update(bbox_is_validated=True)
        checks, opens = read()
        self.assertTrue(str(beetle.id) in checks and str(beetle.id) not in opens)

    def test_each_player_has_their_own(self):
        other = get_user_model().objects.create_user("faster-other", password="x")
        with game.shared_pools():
            self.assertIsNot(game._Grids("odd", self.user).pools, game._Grids("odd", other).pools)
        self.assertIsNot(game._Grids("odd", self.user).pools, game._Grids("odd", self.user).pools)   # shared by nobody

    def test_once_for_both_goes_at_growing_a_batch(self):
        item = {"a": str(self.affinis[20].id), "b": None, "check": False}
        rnd = GameRound.objects.create(player=self.user, mode="classify", items=[item])
        cache.set(game_grow.SPEC.format(rnd.id), {"size": 3, "fresh_only": False, "misses": 0}, 60)
        shared = []

        def has_it_already(*args, **kwargs):
            shared.append(game.grid_pools.get())
            return [dict(item)]

        with mock.patch.object(game, "build_chosen", side_effect=has_it_already):
            self.assertEqual(game_grow.grow(rnd), 0)
        self.assertEqual(len(shared), 2)
        self.assertIsNotNone(shared[0])
        self.assertIs(shared[0], shared[1])
        self.assertIsNone(game.grid_pools.get())

    def test_grids_are_built_from_it(self):
        for mode, step in (("odd", 4), ("select", 6)):
            at(self.user, mode, step)
            with game.shared_pools():
                self.assertEqual(len(game.build_grid_items(mode, self.user, 2)), 2)


class NotAgainTests(Answers, GameCase):
    """A beetle on its way to the player keeps every other photo of its specimen out of the batches that follow."""

    def setUp(self):
        super().setUp()
        self.one, self.two, self.other = self.photos("SPEC-1", " spec-1", "SPEC-2")
        self.item, self.again, self.fine = (
            {"a": str(roi.id), "b": None, "check": True, "mode": "classify"} for roi in (self.one, self.two, self.other))

    def test_a_growing_batch(self):
        rnd = GameRound.objects.create(player=self.user, mode="classify", items=[self.item])
        self.assertEqual(game_grow._taken(rnd), {str(self.one.id), str(self.two.id)})

    def test_the_batch_built_ahead(self):
        rnd = GameRound.objects.create(player=self.user, mode="classify", items=[self.item])
        ahead = GameRound.objects.create(player=self.user, mode="classify", items=[self.again, self.fine])
        ahead.notice = ""
        with mock.patch.object(game_grow, "start_round", return_value=ahead):
            self.assertEqual(game_views._build_ahead(rnd, 0).items, [self.fine])

    def test_a_batch_kept_warm_for_a_game(self):
        self.unlock_mode("classify")
        info = game_levels.for_player(self.user)
        self.answer(self.one, ago=timedelta(0), is_check=True)
        chosen = game.play_mode(self.user, info)
        cache.set(game_warm.KEY.format(self.user.pk, chosen), {
            "items": [self.again, self.fine], "at": self.now.timestamp(), "notice": "",
            "sig": game_warm._signature(info, game.player_focus(self.user))}, 60)
        self.assertEqual(game_warm.take(self.user, "mixed").items, [self.fine])


class NameLinkTests(TestCase):
    """The links of names, from the rows that can hold them: as if every row of the species list was looked at in turn."""

    def species(self, species_id, scientific_name, genus="", species="", **above):
        Taxon.objects.create(path=f"{Taxon.objects.count() + 1:04d}", depth=1, valid_species_id=species_id,
                             scientific_name=scientific_name, genus=genus, species=species, **above)

    def link(self, name):
        return resolve_rank_urls([("species", name)]).get(("species", " ".join(name.replace("_", " ").split()).lower()))

    def test_a_species_in_every_way_it_is_written(self):
        self.species("T-1", "Ips typographus", "Ips", "typographus")
        self.species("T-2", "Xyleborus affinis Eichhoff, 1868", "Xyleborus", "affinis")   # with its authority
        self.species("T-3", "Hypothenemus sp. 4", "Hypothenemus")                         # no species of its own
        self.species("T-4", None, "Platypus", "cylindrus")                                # no scientific name
        self.species("T-5", "Xylosandrus_compactus")                                      # nothing else
        self.species("T-6", "An older name", "Euwallacea", "fornicatus")
        self.species("T-7", " Ips  sexdentatus", "Ips ", " sexdentatus")
        self.species("T-8", "Xyleborus müllerí", "Xyleborus", "müllerí")
        self.species("T-9", "Ips typographus japonicus", "Ips", "typographus japonicus")
        for name, species_id in (
            ("Ips typographus", "T-1"), ("Ips_typographus", "T-1"), ("  IPS \t typographus ", "T-1"),
            ("Xyleborus affinis", "T-2"), ("xyleborus affinis eichhoff, 1868", "T-2"),
            ("Hypothenemus sp. 4", "T-3"), ("Platypus cylindrus", "T-4"), ("Xylosandrus compactus", "T-5"),
            ("Euwallacea fornicatus", "T-6"), ("An older name", "T-6"), ("Ips sexdentatus", "T-7"),
            ("XYLEBORUS MÜLLERÍ", "T-8"), ("Ips typographus japonicus", "T-9"),
        ):
            with self.subTest(name):
                self.assertEqual(self.link(name), taxon_url("species", species_id=species_id))
        for name in ("Ips", "typographus", "Hypothenemus", "Ips japonicus", "Ips typo%", "Xyleborus mullerí", "Ips cembrae"):
            with self.subTest(name):
                self.assertIsNone(self.link(name))

    def test_the_first_row_with_a_name_gives_its_link(self):
        self.species("", "Ips typographus", "Ips", "typographus", subfamily="Scolytinae", tribe="")   # nothing to point at
        self.species("T-1", "Another name", "Ips", "typographus", subfamily="Scolytinae", tribe="Ipini")
        self.species("T-2", "Ips typographus", "Ips", "typographus", subfamily="Platypodinae", tribe="Ipini")
        self.species("T-3", "Ips typographus", "Ips", "typographus", subfamily="Platypodinae", tribe="Platypodini")
        urls = resolve_rank_urls([("species", "Ips typographus"), ("genus", "ips"), ("tribe", "IPINI"),
                                  ("tribe", "Platypodini"), ("subfamily", "Platypodinae"), ("tribe", "None of ours")])
        self.assertEqual(urls, {
            ("species", "ips typographus"): taxon_url("species", species_id="T-1"),
            ("genus", "ips"): taxon_url("genus", subfamily="Scolytinae", tribe="", genus="Ips"),
            ("tribe", "ipini"): taxon_url("tribe", subfamily="Scolytinae", tribe="Ipini"),
            ("tribe", "platypodini"): taxon_url("tribe", subfamily="Platypodinae", tribe="Platypodini"),
            ("subfamily", "platypodinae"): taxon_url("subfamily", subfamily="Platypodinae"),
        })

    def test_a_few_queries_however_many_names(self):
        for n in range(40):
            self.species(f"T-{n}", f"Ips species{n}", "Ips", f"species{n}", subfamily="Scolytinae", tribe=f"Tribe{n}")
        species = [("species", f"Ips species{n}") for n in range(40)]
        above = [("genus", "Ips"), ("subfamily", "Scolytinae"), *(("tribe", f"Tribe{n}") for n in range(40))]
        for names, queries in ((species, 2), (above, 1), (species + above, 3), ([("species", " ")], 0), ([], 0)):
            with self.subTest(queries=queries), self.assertNumQueries(queries):
                self.assertEqual(len(resolve_rank_urls(names)), len(names) if queries else 0)


class NewBeetleTests(TestCase):
    def test_a_photo_s_specimen_as_the_database_compares_it(self):
        """game.SPECIMEN_NAME, which among() and the pools use, is the name reveals() keeps a specimen by."""
        for typed, name in ((" A-1 ", "a-1"), ("a-1", "a-1"), ("\tA-1", "\ta-1"), ("  ", ""), ("", ""), (None, "")):
            beetle = make_beetle(depicts_specimen=typed)
            self.assertEqual(Beetles.objects.values_list(game.SPECIMEN_NAME, flat=True).get(pk=beetle.pk), name)
