"""
Fact Check: the rules by themselves (fact_game_rules.py). What an answer means, what it pays, when readers or an
editor settle a statement, what a check is, and which names can stand in for each other. No database.
"""
from django.test import SimpleTestCase

from beetlesgallery.beetles_app import fact_game_rules as rules
from beetlesgallery.beetles_app.fact_game_rules import MADE, REAL, SETTLED, SURE, Stated, grain, judge, mm, name_keys, scientific

K = 0.7 / 0.3   # what a wrong claim costs for each point it earns when right (game_scoring.wrong_cost)
WORK, BONUS, COST = 45, 15, -45.0
ANSWERS = ("yes", "no", "absent")
OPEN, HIGH, EDITED = Stated(0.6), Stated(0.8), Stated(0.6, editor=True)
AGREE, DENY = [True] * 3, [False] * 3   # three proven readers


def paid(choice, kind, stated, readers=(), gone="", reliable=True):
    return rules.points(choice, judge(choice, kind, stated, readers, gone), reliable, WORK, BONUS, K)


def all_three(kind, stated, readers=(), gone="", reliable=True):
    """The points for yes, no and not mentioned."""
    return [paid(choice, kind, stated, readers, gone, reliable) for choice in ANSWERS]


class ConfidenceTests(SimpleTestCase):
    def test_the_release_says_how_sure_we_start(self):
        for level, sure in (("high", 0.8), ("medium", 0.6), ("low", 0.4), ("doubted", 0.25), ("", 0.4), ("new word", 0.4)):
            with self.subTest(level=level):
                self.assertEqual(rules.release_confidence(level), sure)
        self.assertEqual(rules.release_confidence("high", disputed=True), 0.25)
        self.assertEqual(rules.release_confidence("high", against=2), 0.25)

    def test_readers_move_it_like_a_running_average_in_which_the_release_counts_twice(self):
        self.assertEqual(rules.moved(0.6, 0, 0), 0.6)
        self.assertAlmostEqual(rules.moved(0.6, 1, 0), 2.2 / 3)
        self.assertAlmostEqual(rules.moved(0.6, 0, 1), 1.2 / 3)
        self.assertAlmostEqual(rules.moved(0.6, 2, 1), 3.2 / 5)

    def test_three_readers_of_whom_four_in_five_agree_settle_it(self):
        for same, readers, settled in ((2, 2, False), (3, 3, True), (2, 3, False), (3, 4, False), (4, 5, True), (8, 10, True),
                                       (7, 10, False)):
            with self.subTest(same=same, readers=readers):
                self.assertEqual(rules.settled_by(same, readers), settled)

    def test_weighted_experts_still_require_three_distinct_proven_readers(self):
        # 1 Literature expert (2.0) + 1 proven reader (1.0) = weight 3.0, only 2 people -> must NOT settle
        self.assertFalse(rules.settled_by(3.0, 3.0, distinct=2))
        self.assertEqual(judge("yes", REAL, OPEN, [(True, 2.0), (True, 1.0)]).settled, "")
        self.assertEqual(judge("yes", REAL, OPEN, [(True, 2.0), (True, 2.0)]).settled, "")
        # 3 distinct readers: 1 expert + 1 reader agree vs 1 disagrees = 3/4 (75% < 80%) -> still open
        self.assertEqual(judge("yes", REAL, OPEN, [(True, 2.0), (True, 1.0), (False, 1.0)]).settled, "")
        # 3 distinct readers: 2 experts agree vs 1 reader disagrees = 4/5 (80%) -> settles
        outcome = judge("yes", REAL, OPEN, [(True, 2.0), (True, 2.0), (False, 1.0)])
        self.assertEqual((outcome.settled, outcome.says), ("readers", True))

    def test_recall_points_require_paid_reliable_reader(self):
        right = rules.judge_recall("yes", SETTLED, EDITED)
        wrong = rules.judge_recall("no", SETTLED, EDITED)
        self.assertEqual(rules.recall_points("yes", right, 10, K, paid=True), 10.0)
        self.assertEqual(rules.recall_points("yes", right, 10, K, paid=False), 0.0)
        self.assertEqual(rules.recall_points("no", wrong, 10, K, paid=True), 0.0)
        self.assertEqual(rules.recall_points("no", wrong, 10, K, paid=False), 0.0)


class RealStatementTests(SimpleTestCase):
    """A fact of ours that is not settled: reading pays for the work, whatever the answer, and never costs."""

    def test_any_answer_earns_the_work_points(self):
        for stated in (OPEN, HIGH, Stated(0.25)):
            self.assertEqual(all_three(REAL, stated), [WORK, WORK, WORK])
        outcome = judge("no", REAL, OPEN)
        self.assertEqual((outcome.says, outcome.settled, outcome.check, outcome.right, outcome.proof), (True, "", "", None, None))

    def test_skipping_and_a_source_that_does_not_open_are_never_judged(self):
        for choice in ("skip", "no_access", ""):
            for kind, stated in ((REAL, OPEN), (MADE, None), (SETTLED, EDITED)):
                outcome = judge(choice, kind, stated)
                self.assertEqual((outcome.right, outcome.proof, rules.points(choice, outcome, True, WORK, BONUS, K)), (None, None, 0))

    def test_settled_later_it_pays_a_bonus_to_those_who_answered_that_way_and_costs_nobody(self):
        for stated, readers, gone, by in ((EDITED, (), "", "editor"), (OPEN, AGREE, "", "readers")):
            self.assertEqual(all_three(REAL, stated, readers, gone), [WORK + BONUS, WORK, WORK])
            self.assertEqual(judge("yes", REAL, stated, readers, gone).settled, by)
        for stated, readers, gone, by in ((None, (), "editor", "editor"), (OPEN, DENY, "", "readers"), (None, DENY, "dropped", "readers")):
            self.assertEqual(all_three(REAL, stated, readers, gone), [WORK, WORK + BONUS, WORK + BONUS])
            self.assertEqual(judge("no", REAL, stated, readers, gone).settled, by)

    def test_two_readers_or_readers_who_differ_settle_nothing(self):
        for readers in ([True, True], [True, True, False], [True, True, True, False], [False, False]):
            outcome = judge("yes", REAL, OPEN, readers)
            self.assertEqual((outcome.settled, outcome.right), ("", None))
        self.assertEqual(judge("yes", REAL, OPEN, [True] * 4 + [False]).settled, "readers")

    def test_an_editor_always_wins_over_readers(self):
        self.assertEqual(all_three(REAL, EDITED, DENY), [WORK + BONUS, WORK, WORK])
        self.assertEqual(judge("yes", REAL, EDITED, DENY).settled, "editor")
        self.assertEqual(all_three(REAL, None, AGREE, "editor"), [WORK, WORK + BONUS, WORK + BONUS])

    def test_a_fact_that_a_release_left_out_stays_open(self):
        outcome = judge("yes", REAL, None, gone="dropped")
        self.assertEqual((outcome.says, outcome.confidence, outcome.settled, outcome.right), (False, 0.5, "", None))
        self.assertEqual(all_three(REAL, None, gone="dropped"), [WORK, WORK, WORK])

    def test_how_sure_we_are_follows_readers_and_votes(self):
        self.assertAlmostEqual(judge("yes", REAL, OPEN, [True]).confidence, 2.2 / 3)
        self.assertAlmostEqual(judge("yes", REAL, OPEN, [True, False]).confidence, 2.2 / 4)
        self.assertAlmostEqual(judge("yes", REAL, Stated(0.6, False, 1, 0)).confidence, 1.7 / 2.5)   # a vote counts half
        self.assertAlmostEqual(judge("yes", REAL, Stated(0.6, False, 1, 2)).confidence, 1.7 / 3.5)
        self.assertEqual(judge("yes", REAL, EDITED, [False]).confidence, 1.0)
        self.assertAlmostEqual(judge("no", MADE, None, [True]).confidence, 1.8 / 3)                 # who found it speaks against "not there"


class CheckTests(SimpleTestCase):
    """A check answered right earns the work points. Missed, it costs, but only where we are certain."""

    def test_a_made_up_statement(self):
        self.assertEqual(all_three(MADE, None), [COST, WORK, WORK])
        self.assertEqual([judge(choice, MADE, None).proof for choice in ANSWERS], [False, True, True])
        self.assertEqual(judge("yes", MADE, None).check, "certain")

    def test_readers_cannot_make_a_made_up_statement_true(self):
        self.assertEqual(all_three(MADE, None, AGREE), [COST, WORK, WORK])   # only a fact on the pages can
        self.assertEqual(all_three(MADE, None, DENY), [COST, WORK, WORK])
        self.assertEqual(judge("no", MADE, None, DENY).settled, "readers")

    def test_a_made_up_statement_that_became_a_fact_is_no_check_any_more(self):
        self.assertEqual(all_three(MADE, OPEN), [WORK, WORK, WORK])                  # a release has it now: open
        self.assertEqual(all_three(MADE, EDITED), [WORK + BONUS, WORK, WORK])        # an editor added it: who said yes was right
        self.assertEqual([judge(choice, MADE, EDITED).proof for choice in ANSWERS], [None, None, None])

    def test_a_settled_fact(self):
        for stated, readers in ((EDITED, ()), (OPEN, AGREE), (HIGH, AGREE)):
            self.assertEqual(all_three(SETTLED, stated, readers), [WORK, COST, COST])
        self.assertEqual([judge(choice, SETTLED, EDITED).proof for choice in ANSWERS], [True, False, False])

    def test_what_readers_settled_is_a_check_but_proves_nobody(self):
        self.assertEqual([judge(choice, SETTLED, OPEN, AGREE).proof for choice in ANSWERS], [None, None, None])
        self.assertEqual([judge(choice, SETTLED, HIGH, AGREE).proof for choice in ANSWERS], [True, False, False])   # the release is sure too
        self.assertEqual([judge(choice, SETTLED, HIGH, DENY).proof for choice in ANSWERS], [True, False, False])    # readers never change it

    def test_a_settled_fact_that_is_removed_pays_the_denial_back(self):
        self.assertEqual(all_three(SETTLED, None, gone="editor"), [WORK, WORK + BONUS, WORK + BONUS])
        self.assertEqual(all_three(SETTLED, OPEN, DENY), [WORK, WORK + BONUS, WORK + BONUS])   # readers turned against it

    def test_a_settled_fact_that_is_open_again_costs_nothing(self):
        self.assertEqual(all_three(SETTLED, OPEN), [WORK, WORK, WORK])
        self.assertEqual(all_three(SETTLED, OPEN, [True, True]), [WORK, WORK, WORK])
        self.assertEqual(all_three(SETTLED, HIGH), [WORK, 0, 0])   # still one the release is sure of
        self.assertEqual(all_three(SETTLED, None, gone="dropped"), [WORK, WORK, WORK])

    def test_a_fact_the_release_is_sure_of_never_costs(self):
        self.assertEqual(all_three(SURE, HIGH), [WORK, 0, 0])
        self.assertEqual([judge(choice, SURE, HIGH).proof for choice in ANSWERS], [True, False, False])
        self.assertEqual(judge("no", SURE, HIGH).check, "fairly")
        for later, readers in ((EDITED, ()), (HIGH, AGREE)):   # settled since: still no cost, it was not when they answered
            self.assertEqual(all_three(SURE, later, readers), [WORK, 0, 0])

    def test_a_fact_the_release_is_no_longer_sure_of_is_no_check(self):
        self.assertEqual(all_three(SURE, OPEN), [WORK, WORK, WORK])
        self.assertEqual(all_three(SURE, None, gone="editor"), [WORK, WORK + BONUS, WORK + BONUS])
        self.assertEqual(all_three(SURE, HIGH, DENY), [WORK, WORK + BONUS, WORK + BONUS])
        self.assertIsNone(judge("no", SURE, OPEN).proof)

    def test_wrong_opt_scoring_across_all_kinds(self):
        # MADE: picking a distractor fails the CERTAIN check (costs even when unreliable)
        out_made = judge("wrong_opt", MADE, None)
        self.assertEqual((out_made.check, out_made.right, out_made.proof), ("certain", False, False))
        self.assertEqual(paid("wrong_opt", MADE, None), COST)
        self.assertEqual(paid("wrong_opt", MADE, None, reliable=False), COST)
        # SETTLED: fails CERTAIN check
        out_settled = judge("wrong_opt", SETTLED, EDITED)
        self.assertEqual((out_settled.check, out_settled.right, out_settled.proof), ("certain", False, False))
        self.assertEqual(paid("wrong_opt", SETTLED, EDITED), COST)
        # SURE: misses FAIRLY check (0 points, proof=False)
        out_sure = judge("wrong_opt", SURE, HIGH)
        self.assertEqual((out_sure.check, out_sure.right, out_sure.proof), ("fairly", False, False))
        self.assertEqual(paid("wrong_opt", SURE, HIGH), 0.0)
        # REAL (unsettled or later settled): right=False, proof=None, 0.0 points (zero penalty, zero work points)
        out_real = judge("wrong_opt", REAL, OPEN)
        self.assertEqual((out_real.check, out_real.right, out_real.proof), ("", False, None))
        self.assertEqual(paid("wrong_opt", REAL, OPEN), 0.0)
        self.assertEqual(paid("wrong_opt", REAL, EDITED), 0.0)
        # MADE that later became a fact (release or editor added picked option): evaluated like YES for retro-credit
        out_open = judge("wrong_opt", MADE, OPEN)
        self.assertEqual((out_open.check, out_open.right, out_open.proof), ("", None, None))
        self.assertEqual(paid("wrong_opt", MADE, OPEN), WORK)
        out_added = judge("wrong_opt", MADE, EDITED)
        self.assertEqual((out_added.check, out_added.right, out_added.proof), ("", True, None))
        self.assertEqual(paid("wrong_opt", MADE, EDITED), WORK + BONUS)
        self.assertEqual(paid("wrong_opt", MADE, EDITED, reliable=False), 0.0)


class ReliableTests(SimpleTestCase):
    def test_the_first_few_checks_are_a_grace_period(self):
        for recent, good in (([], True), ([False] * 4, True), ([False] * 5, False), ([True] * 4 + [False], True),
                             ([True] * 3 + [False] * 2, False), ([True] * 16 + [False] * 4, True), ([True] * 15 + [False] * 5, False)):
            with self.subTest(recent=recent):
                self.assertEqual(rules.reliable(recent, 5, 0.8), good)

    def test_an_answer_given_while_the_checks_were_bad_earns_nothing_but_a_missed_check_still_costs(self):
        self.assertEqual(all_three(REAL, OPEN, reliable=False), [0, 0, 0])
        self.assertEqual(all_three(REAL, EDITED, reliable=False), [0, 0, 0])   # no bonus either
        self.assertEqual(all_three(MADE, None, reliable=False), [COST, 0, 0])
        self.assertEqual(all_three(SETTLED, EDITED, reliable=False), [0, COST, COST])
        self.assertEqual(str(paid("no", MADE, None, reliable=False)), "0.0")

    def test_a_proven_reader_has_enough_checks_nearly_all_right(self):
        for checks, right, proven in ((9, 9, False), (10, 10, True), (10, 9, True), (10, 8, False), (20, 18, True), (20, 17, False)):
            self.assertEqual(rules.proven(checks, right, 10, 0.9), proven)

    def test_why_the_points_changed(self):
        self.assertEqual(rules.why("updated", "readers"), "updated")
        self.assertEqual(rules.why("release", ""), "release")
        self.assertEqual(rules.why("", "readers"), "readers")
        self.assertEqual(rules.why("", "editor"), "updated")
        self.assertEqual(rules.why("", ""), "moved")


class ClickingThroughTests(SimpleTestCase):
    """Nobody earns steady points without reading: not by saying yes to everything, and not by saying no."""

    def play(self, answer, known, statements=300):
        """The points of each answer of somebody who plays this many statements: every tenth is made up, every tenth
        a fact we know, the others facts of ours that are not settled. ``answer(kind)`` is what they say."""
        earned, checks = [], []
        for n in range(statements):
            kind = MADE if n % 10 == 0 else known if n % 10 == 5 else REAL
            stated = None if kind == MADE else EDITED if kind == SETTLED else HIGH if kind == SURE else OPEN
            said = answer(kind)
            outcome = judge(said, kind, stated)
            earned.append(rules.points(said, outcome, rules.reliable(checks[-20:], 5, 0.8), WORK, BONUS, K))
            if outcome.proof is not None:
                checks.append(outcome.proof)
        return earned

    def test_yes_to_everything_and_no_to_everything(self):
        for known in (SETTLED, SURE):   # with settled facts to check against, and at the start, when there are none
            for always in ("yes", "no", "absent"):
                with self.subTest(known=known, always=always):
                    earned = self.play(lambda kind: always, known)
                    self.assertLessEqual(max(earned[60:]), 0)   # after the grace period no answer earns anything
                    self.assertLessEqual(sum(earned[60:]), 0)

    def test_reading_pays(self):
        for known in (SETTLED, SURE):
            earned = self.play(lambda kind: "no" if kind == MADE else "yes", known)
            self.assertEqual(sum(earned), 300 * WORK)

    def test_a_careful_reader_who_misses_a_check_now_and_then_keeps_earning(self):
        seen = iter(range(1000))
        earned = self.play(lambda kind: "yes" if kind == MADE and next(seen) % 6 == 0 else "no" if kind == MADE else "yes", SETTLED)
        self.assertEqual(min(one for one in earned if one > 0), WORK)
        self.assertEqual(sum(1 for one in earned if one == 0), 0)   # one check in twelve missed: never below the mark


class NameTests(SimpleTestCase):
    def test_the_name_without_its_author(self):
        for label, name in (("Pinus radiata D.Don", "Pinus radiata"), ("Picea abies (L.) H.Karst.", "Picea abies"), ("Pinus L.", "Pinus"),
                            ("Graphium Corda, 1837", "Graphium"), ("Pinus von Mueller", "Pinus"), ("Pinaceae", ""),
                            ("Hymenoptera", ""), ("southern pines", ""), ("", "")):
            with self.subTest(label=label):
                self.assertEqual(scientific(label), name)

    def test_only_names_of_the_same_grain_go_together(self):
        for section, label, target, aspect, expected in (
                ("hosts", "Pinus radiata D.Don", "gbif:1", "", "species"), ("hosts", "Pinus L.", "gbif:2", "", "genus"),
                ("hosts", "Pinaceae", "gbif:3", "", None), ("hosts", "southern pines", "unmatched:plant:southern pines", "", None),
                ("fungi", "Ophiostoma ips (Rumbold) Nannf.", "gbif:4", "", "species"), ("fungi", "Ophiostoma ips", "people:ophiostoma ips", "", None),
                ("places", "Germany", "country:DE", "", "country"), ("places", "Bavaria", "subdivision:DE-BY", "", "subdivision"),
                ("places", "Europe", "", "", None),
                ("size", "2–2.5 mm", "", "body length", "size:body length"), ("size", "2 mm", "", "body width", "size:body width"),
                ("size", "about two", "", "body length", None), ("size", "2 mm", "", "", None)):
            with self.subTest(label=label):
                self.assertEqual(grain(section, label, target, aspect), expected)

    def test_names_that_mean_the_same_share_a_key(self):
        same = set(name_keys("hosts", "Pinus radiata D.Don", "gbif:1")) & set(name_keys("hosts", "Pinus radiata", "people:pinus radiata"))
        self.assertEqual(same, {"name:pinus radiata"})
        self.assertTrue(set(name_keys("hosts", "Pinus radiata D. Don", "gbif:1")) & set(name_keys("hosts", "Pinus insignis Douglas", "gbif:1")))
        self.assertFalse(set(name_keys("hosts", "Pinus radiata D.Don", "gbif:1")) & set(name_keys("hosts", "Pinus nigra J.F.Arnold", "gbif:9")))
        # two states called the same in different countries are not the same place
        brazil, colombia = (name_keys("places", "Amazonas", f"subdivision:{code}", country) for code, country in (("BR-AM", "Brazil"), ("CO-AMA", "Colombia")))
        self.assertFalse(set(brazil) & set(colombia))
        self.assertTrue(set(brazil) & set(name_keys("places", "Amazonas", "people:amazonas", "Brazil")))   # one that somebody typed
        self.assertEqual(name_keys("size", "2–2.5 mm"), name_keys("size", "2.0-2.50  mm"))
        self.assertNotEqual(name_keys("size", "2–2.5 mm"), name_keys("size", "2–3 mm"))
        self.assertEqual(name_keys("hosts", "Pinus radiata D.Don", "gbif:1")[0], "name:pinus radiata")   # answers are counted by it

    def test_the_middle_of_a_size(self):
        self.assertEqual(mm("2–2.5 mm"), 2.25)
        self.assertEqual(mm("3 mm"), 3)
        self.assertIsNone(mm("large"))
