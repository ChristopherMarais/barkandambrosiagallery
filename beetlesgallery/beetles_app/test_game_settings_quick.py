"""
The label proposals on the Game settings page: only those of the page that is shown are worked out (game.ConsensusPages),
and they are the same ones, in the same order, as when all of them are (game.consensus).
"""
import random
import re
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.test import override_settings
from django.urls import reverse

from beetlesgallery.beetles_app import game, game_applied, game_trust, game_views, orient_applied
from beetlesgallery.beetles_app.models import Beetles, GameAnswer, GamePreference, GameRound, LabelReview, OrientReview
from beetlesgallery.beetles_app.test_game import TrustCase


class ProposalsCase(TrustCase):
    def setUp(self):
        super().setUp()
        self.players = [get_user_model().objects.create_user(f"pl{i}", password="pw") for i in range(6)]
        self.known = self.roi(self.t_affinis)   # validated: what the others are compared with

    def open(self, taxon=None):
        """A beetle nobody has validated."""
        return self.roi(taxon, validated=False)

    def played(self, player, mode, roi, **fields):
        rnd = GameRound.objects.create(player=player, mode=mode, items=[])
        return GameAnswer.objects.create(round=rnd, player=player, mode=mode, index=0, roi=roi, **fields)

    def compared(self, player, roi, rung):
        """Similarity: how close it is to the known beetle, a Xyleborus affinis."""
        return self.played(player, "pair", roi, roi_b=self.known, pair_answer=rung)

    def tapped(self, player, taps, others=(), taxon=None, rank="genus"):
        """Find Them All: the beetles tapped are one of the taxon's group at that rank, the others are not."""
        tiles = [str(b.id) for b in (*taps, *others)]
        return self.played(player, "select", self.known, tiles=tiles, picks=list(range(len(taps))), grid_rank=rank,
                           grid_group=game.lineage(taxon or self.t_affinis, rank))

    def odd(self, player, odd_one, rest, taxon=None, rank="genus"):
        """Odd One Out, the odd one found: the rest are of the taxon's group at that rank, the odd one is not."""
        return self.played(player, "odd", odd_one, roi_b=odd_one, tiles=[str(b.id) for b in (odd_one, *rest)], picks=[0],
                           grid_rank=rank, grid_group=game.lineage(taxon or self.t_affinis, rank), **{f"correct_{rank}": True})

    def make_expert(self, player):
        for taxon in (self.t_affinis, self.t_ferr, self.t_plat):
            self.prove(player, taxon)

    def all_the_same(self, voters=None, size=5):
        """Page by page the same proposals as all of them at once, which are returned by beetle."""
        whole, pages = game.consensus(voters=voters), game.ConsensusPages(voters)
        self.assertEqual([entry for page in Paginator(pages, size) for entry in page], whole)
        self.assertEqual(len(pages), len(whole))
        return {entry["roi"].id: entry for entry in whole}


class SameProposalsTests(ProposalsCase):
    def test_names_comparisons_taps_and_an_expert(self):
        a, b, c, expert = self.players[:4]
        self.make_expert(expert)
        named, tapped, both, compared, unsure, rest, trusted = beetles = [self.open(self.t_ferr) for _ in range(7)]
        for player in (a, b, c):
            self.label(player, named, self.t_affinis)
        self.label(c, named, self.t_plat)   # changed their mind: the last name counts, and the answers are four
        self.tapped(a, [tapped, both], taxon=self.t_xylo)
        self.tapped(b, [tapped], rank="tribe")
        self.tapped(b, [tapped])            # a second tap of the same player: an answer more, not a vote more
        self.label(a, both, self.t_ferr)
        self.compared(a, compared, "genus")
        self.compared(b, compared, "different")
        self.compared(b, unsure, "unsure")
        self.odd(c, self.open(), [rest, tapped])
        self.label(expert, trusted, self.t_plat)
        found = self.all_the_same()
        self.assertEqual({k: v["answers"] for k, v in found.items()}, dict(zip([b.id for b in beetles], (4, 4, 2, 2, 1, 1, 1))))
        self.assertEqual([found[b.id]["players"] for b in beetles], [3, 3, 1, 2, 1, 1, 1])
        self.assertEqual(found[trusted.id]["trusted_rank"], "species")
        self.assertEqual(found[trusted.id]["taxon"], self.t_plat)
        self.assertEqual(found[rest.id]["ranks"]["genus"]["value"], "Xyleborus")
        self.assertFalse(any(found[unsure.id]["ranks"].values()))

    def test_what_players_say_a_beetle_is_not(self):
        doubted, ruled_out, runner_up, elsewhere = [self.open() for _ in range(4)]
        for beetle in (doubted, ruled_out, runner_up):
            self.label(self.players[0], beetle, self.t_affinis)
        self.label(self.players[1], runner_up, self.t_plat)
        self.label(self.players[1], elsewhere, self.t_affinis)
        for player in self.players[2:5]:   # they left these two untapped, and one of them the first as well
            self.tapped(player, [self.known], [ruled_out, runner_up] + [doubted] * (player == self.players[2]), rank="subfamily")
        found = {k: v["ranks"]["subfamily"] for k, v in self.all_the_same(size=1).items()}
        self.assertEqual((found[doubted.id]["value"], found[doubted.id]["against"]), ("Scolytinae", 1))
        self.assertIsNone(found[ruled_out.id])
        self.assertEqual((found[runner_up.id]["value"], found[runner_up.id]["ruled_out"]), ("Platypodinae", ["Scolytinae"]))
        self.assertEqual((found[elsewhere.id]["value"], found[elsewhere.id]["against"]), ("Scolytinae", 0))

    def test_left_out(self):
        kept, skipped, validated, deleted, checked, picked, untapped = [self.open(self.t_affinis) for _ in range(7)]
        for beetle in (kept, validated, deleted):
            self.label(self.players[0], beetle, self.t_affinis)
            self.tapped(self.players[1], [beetle])
        self.played(self.players[0], "classify", skipped, skipped=True)
        self.answer(self.players[0], checked)
        self.odd(self.players[0], picked, [self.known])
        self.tapped(self.players[0], [self.known], [untapped])
        self.played(self.players[2], "select", self.known, tiles=[str(kept.id)], picks=[0], flagged=[0], grid_rank="genus",
                    grid_group=game.lineage(self.t_affinis, "genus"))   # flagged as a bad photo: no tap
        Beetles.objects.filter(id=validated.id).update(bbox_is_validated=True)
        Beetles.objects.filter(id=deleted.id).update(is_deleted=True)
        found = self.all_the_same()
        self.assertEqual({k: v["answers"] for k, v in found.items()}, {kept.id: 2})

    def test_only_the_answers_of_the_voters(self):
        mine, theirs, ours = [self.open() for _ in range(3)]
        for player, beetles in ((self.players[0], (mine, ours)), (self.players[1], (theirs, ours))):
            for beetle in beetles:
                self.label(player, beetle, self.t_affinis)
                self.tapped(player, [beetle])
        found = self.all_the_same(voters={self.players[0].id})
        self.assertEqual({k: v["answers"] for k, v in found.items()}, {mine.id: 2, ours.id: 2})
        self.assertEqual(self.all_the_same(voters=set()), {})
        self.assertEqual(len(self.all_the_same()), 3)

    def test_most_answers_first_and_as_many_by_their_id(self):
        beetles = [self.open() for _ in range(9)]
        for i, beetle in enumerate(beetles):
            for player in self.players[:1 + i % 3]:   # one, two or three answers: three beetles with each
                if i % 2:
                    self.label(player, beetle, self.t_affinis)
                else:
                    self.tapped(player, [beetle])
        order = list(self.all_the_same(size=4))
        self.assertEqual(order, sorted(order, key=lambda pk: (-(1 + [b.id for b in beetles].index(pk) % 3), str(pk))))

    def test_a_tap_never_makes_an_expert_s_verdict(self):
        """Also when it is set to count as much as a name: the Scoring page says never."""
        expert = self.players[0]
        self.make_expert(expert)
        tapped, named = self.open(), self.open()
        self.tapped(expert, [tapped])
        self.label(expert, named, self.t_affinis)
        for weight in (1.0, 0.8):
            with override_settings(GAME_SELECT_TAP_WEIGHT=weight):
                found = self.all_the_same(size=1)
            self.assertEqual([found[b.id]["trusted_rank"] for b in (tapped, named)], ["", "species"])

    def test_taps_that_count_for_nothing(self):
        """The Scoring page allows 0. A beetle with taps only then has no proposal; the page failed on it before."""
        tapped, both = self.open(), self.open()
        self.tapped(self.players[0], [tapped, both])
        self.label(self.players[1], both, self.t_affinis)
        with override_settings(GAME_SELECT_TAP_WEIGHT=0):
            found = self.all_the_same()
        self.assertEqual({k: v["answers"] for k, v in found.items()}, {both.id: 1})
        self.assertEqual(found[both.id]["ranks"]["genus"]["support"], 1)

    def test_many_answers_of_every_kind(self):
        dice, taxa = random.Random(7), (self.t_affinis, self.t_ferr, self.t_xylo, self.t_ambro, self.t_plat)
        for player in self.players[:2]:
            self.make_expert(player)
        self.prove(self.players[2], self.t_affinis, correct=False)
        beetles = [self.open(dice.choice((*taxa, None))) for _ in range(30)]
        for _ in range(150):
            player, taxon, rank = dice.choice(self.players), dice.choice(taxa), dice.choice(game.RANKS)
            some = dice.sample(beetles, 5)
            dice.choice((
                lambda: self.label(player, some[0], taxon),
                lambda: self.compared(player, some[0], dice.choice(("different", "tribe", "genus", "species", "unsure"))),
                lambda: self.tapped(player, some[:2], some[2:], taxon, rank),
                lambda: self.odd(player, some[0], some[1:], taxon, rank),
            ))()
        found = self.all_the_same(size=7).values()
        ranks = [vote for entry in found for vote in entry["ranks"].values() if vote]
        self.assertTrue(any(vote["ruled_out"] for vote in ranks) and any(vote["trusted"] for vote in ranks))   # it is a mix
        for changed in ({"GAME_NOT_MIN_PLAYERS": 1}, {"GAME_SELECT_TAP_WEIGHT": 1.0}, {"GAME_SELECT_TAP_WEIGHT": 0},
                        {"GAME_TRUST_MIN_VOTES": 2}):
            with override_settings(**changed):
                self.all_the_same(voters={p.id for p in self.players[1:5]}, size=7)


class SettingsPageTests(ProposalsCase):
    """Thirty proposals: two pages of the table."""

    def setUp(self):
        super().setUp()
        self.make_expert(self.players[0])
        GamePreference.objects.create(player=self.players[1], granted_perks=["proposals"])
        beetles = [self.open(self.t_ferr) for _ in range(30)]
        for i, beetle in enumerate(beetles):
            self.label(self.players[i % 2], beetle, self.t_affinis)
        self.tapped(self.players[1], beetles[:3], beetles[3:9])
        self.label(self.players[2], self.open(), self.t_affinis)   # their names do not reach the curators
        self.client.force_login(self.superuser)

    def page(self, query=""):
        html = self.client.get(reverse("game_settings") + query).content.decode()
        return re.sub(r'(name="csrfmiddlewaretoken" value=|name="csrf-token" content=)"[^"]+"', "", html)

    def test_the_page_is_the_same_as_with_all_of_them_worked_out(self):
        for query in ("", "?labels_page=2", "?labels_page=99", "?labels_page=zzz", "?players_sort=player&labels_page=2"):
            with mock.patch.object(game, "ConsensusPages", lambda voters: game.consensus(voters=voters)):
                before = self.page(query)
            self.assertIn("Page 2 of 2" if "labels_page=2" in query or "99" in query else "Page 1 of 2", before)
            self.assertTrue(self.page(query) == before, query)

    def test_only_the_page_that_is_shown_is_worked_out(self):
        for query, worked_out in (("", 25), ("?labels_page=2", 5), ("?trusted=1", 30), ("?labels_sort=genus", 30)):
            with mock.patch.object(game_trust.TrustContext, "verdict", autospec=True,
                                   side_effect=game_trust.TrustContext.verdict) as verdict:
                self.page(query)
            self.assertEqual(verdict.call_count, worked_out, query)

    def test_sorted_by_answers_is_the_usual_order(self):
        rows = re.compile(r'<tr class="border-t border-gray-100">.*?</tr>', re.S)
        for query in ("", "&labels_page=2"):
            table = [rows.findall(html[html.index('id="labels"'):html.index('id="orientation"')])
                     for html in (self.page("?" + query), self.page("?labels_sort=-answers" + query))]
            self.assertTrue(table[0])
            self.assertEqual(*table)


class AppliedTests(TrustCase):
    """What the game wrote on beetles: aspects (Game settings) and names (Annotate's filter). The newest review decides."""

    def test_only_a_newest_review_that_applied_it(self):
        aspects = (OrientReview, {"aspect": "dorsal"}, lambda: [review.roi for review in orient_applied.newest_applied()])
        for model, fields, applied in (aspects, (LabelReview, {}, lambda: list(game_applied.applied_rois()))):
            yes, no = model.Decision.ACCEPTED, model.Decision.DISMISSED
            for decisions, shown in (((yes,), True), ((no,), False), ((yes, no), False), ((no, yes), True), ((yes, yes), True), ((), False)):
                with self.subTest(model=model.__name__, decisions=decisions):
                    beetle = self.roi(validated=False)
                    for decision in decisions:
                        model.objects.create(roi=beetle, decision=decision, **fields)
                    self.assertEqual(applied(), [beetle] * shown)
                    Beetles.objects.filter(id=beetle.id).update(is_deleted=True)   # and then it is not among them
                    self.assertEqual(applied(), [])

    @mock.patch.object(game_views, "APPLIED_SHOWN", 3)
    def test_the_page_shows_the_newest_aspects_and_counts_all(self):
        reviews = [OrientReview.objects.create(roi=self.roi(validated=False), decision=OrientReview.Decision.ACCEPTED, aspect="dorsal")
                   for _ in range(5)]
        self.client.force_login(self.superuser)
        page = self.client.get(reverse("game_settings"))
        self.assertEqual([row["roi"] for row in page.context["orient_applied_rows"]], [review.roi for review in reversed(reviews[2:])])
        self.assertEqual(page.context["orient_applied_total"], 5)
        self.assertContains(page, "Applied aspects: the newest 3</h4>")
        with mock.patch.object(game_views, "APPLIED_SHOWN", 5):
            self.assertContains(self.client.get(reverse("game_settings")), "Applied aspects</h4>")
