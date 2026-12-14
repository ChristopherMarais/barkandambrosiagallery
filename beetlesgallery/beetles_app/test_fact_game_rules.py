"""
Check the Source: the rules by themselves (fact_game_rules.py). Which answer is right, how sure we are of it, what it
pays, when readers or an editor settle a question, and which names can stand beside each other. No database.
"""
from django.test import SimpleTestCase

from beetlesgallery.beetles_app import fact_game_rules as rules
from beetlesgallery.beetles_app.fact_game_rules import Stated, grain, judge, mm, name_keys, points, scientific

K = 0.7 / 0.3   # what a wrong claim costs for each point it earns when right (game_scoring.wrong_cost)
PINE, SPRUCE, FIR = "name:pinus radiata", "name:picea abies", "name:abies alba"


def paid(outcome):
    return points(outcome.right, outcome.confidence, 100, K)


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


class PointsTests(SimpleTestCase):
    def test_a_right_answer_earns_in_proportion_to_how_sure_we_are(self):
        self.assertEqual(points(True, 0.9, 100, K), 90)
        self.assertEqual(points(True, 0.6, 100, K), 60)
        self.assertEqual(points(True, 1.0, 100, K), 100)

    def test_a_wrong_answer_costs_only_where_we_are_more_sure_than_not(self):
        self.assertEqual(points(False, 0.9, 100, K), -186.67)
        self.assertEqual(points(False, 0.6, 100, K), -46.67)
        self.assertEqual(points(False, 1.0, 100, K), -233.33)
        for unsure in (0.5, 0.4, 0.25):
            self.assertEqual(points(False, unsure, 100, K), 0)
            self.assertEqual(str(points(False, unsure, 100, K)), "0.0")   # not "-0.0"

    def test_what_is_not_judged_earns_and_costs_nothing(self):
        self.assertEqual(points(None, None, 100, K), 0)

    def test_guessing_loses_where_we_are_sure_and_is_free_where_we_are_not(self):
        # one of four choices at random: right one time in four
        for sure, worth in ((0.9, "loses"), (0.8, "loses"), (0.6, "loses"), (0.5, "wins"), (0.4, "wins")):
            with self.subTest(sure=sure):
                average = 0.25 * points(True, sure, 100, K) + 0.75 * points(False, sure, 100, K)
                self.assertEqual("loses" if average < 0 else "wins", worth)


class JudgingTests(SimpleTestCase):
    """A real question: the pine is what we have for this source; the spruce and the fir were shown beside it."""
    stated = {PINE: Stated(0.6)}

    def test_the_name_we_have_is_right(self):
        self.assertEqual(judge("same", PINE, self.stated)[:3], (True, 0.6, ""))
        self.assertEqual(judge("other", SPRUCE, self.stated)[:3], (False, 0.6, ""))
        self.assertEqual(judge("absent", "", self.stated)[:3], (False, 0.6, ""))

    def test_skipping_and_a_source_that_does_not_open_are_never_judged(self):
        for choice in ("skip", "no_access", ""):
            with self.subTest(choice=choice):
                outcome = judge(choice, "", self.stated)
                self.assertEqual((outcome.right, outcome.confidence, outcome.proof), (None, None, None))
                self.assertEqual(paid(outcome), 0)

    def test_on_a_decoy_the_source_does_not_say_any_of_them(self):
        self.assertEqual(judge("absent", "", {})[:3], (True, 0.9, ""))
        self.assertEqual(judge("other", SPRUCE, {})[:3], (False, 0.9, ""))
        self.assertEqual(paid(judge("absent", "", {})), 90)
        self.assertEqual(paid(judge("other", SPRUCE, {})), -186.67)

    def test_other_readers_who_agree_make_us_surer_and_those_who_say_it_is_not_there_less_sure(self):
        self.assertAlmostEqual(judge("same", PINE, self.stated, [PINE]).confidence, 2.2 / 3)
        self.assertAlmostEqual(judge("same", PINE, self.stated, [""]).confidence, 1.2 / 3)
        self.assertAlmostEqual(judge("same", PINE, self.stated, [PINE, PINE, ""]).confidence, 3.2 / 5)
        # a reader who picked another name says nothing about the pine
        self.assertEqual(judge("same", PINE, self.stated, [SPRUCE]).confidence, 0.6)

    def test_votes_on_the_page_count_half(self):
        self.assertAlmostEqual(judge("same", PINE, {PINE: Stated(0.6, agree=2)}).confidence, 2.2 / 3)
        self.assertAlmostEqual(judge("same", PINE, {PINE: Stated(0.6, question=2)}).confidence, 1.2 / 3)
        self.assertAlmostEqual(judge("same", PINE, {PINE: Stated(0.6, agree=1, question=1)}, [PINE]).confidence, 2.7 / 4)

    def test_readers_settle_it_for_what_we_have(self):
        outcome = judge("same", PINE, self.stated, [PINE, PINE, PINE])
        self.assertEqual(outcome[:3], (True, 1.0, "readers"))
        self.assertEqual(paid(outcome), 100)
        # and whoever said otherwise is charged in full
        self.assertEqual(paid(judge("absent", "", self.stated, [PINE, PINE, PINE])), -233.33)
        self.assertEqual(paid(judge("other", FIR, self.stated, [PINE, PINE, PINE])), -233.33)

    def test_readers_settle_it_against_what_we_have(self):
        readers = ["", "", "", ""]
        self.assertEqual(judge("absent", "", self.stated, readers)[:3], (True, 1.0, "readers"))
        self.assertEqual(judge("same", PINE, self.stated, readers)[:3], (False, 1.0, "readers"))
        self.assertEqual(judge("other", FIR, self.stated, readers)[:3], (False, 1.0, "readers"))

    def test_two_readers_or_readers_who_differ_settle_nothing(self):
        self.assertEqual(judge("same", PINE, self.stated, [PINE, PINE]).settled, "")
        self.assertEqual(judge("same", PINE, self.stated, [PINE, PINE, ""]).settled, "")
        self.assertEqual(judge("same", PINE, self.stated, [PINE, PINE, PINE, SPRUCE]).settled, "")   # 3 of 4

    def test_an_editor_always_wins_over_readers(self):
        by_editor = {PINE: Stated(0.4, editor=True)}
        self.assertEqual(judge("same", PINE, by_editor)[:3], (True, 1.0, "editor"))
        self.assertEqual(judge("same", PINE, by_editor, ["", "", "", ""])[:3], (True, 1.0, "editor"))
        self.assertEqual(judge("absent", "", by_editor, ["", "", "", ""])[:3], (False, 1.0, "editor"))

    def test_a_fact_an_editor_took_away_is_settled_as_not_there(self):
        self.assertEqual(judge("absent", "", {}, gone="editor")[:3], (True, 1.0, "editor"))
        self.assertEqual(judge("same", PINE, {}, gone="editor")[:3], (False, 1.0, "editor"))
        self.assertEqual(judge("same", PINE, {}, [PINE, PINE, PINE], gone="editor")[:3], (False, 1.0, "editor"))

    def test_a_fact_that_a_release_left_out_costs_nobody(self):
        # nobody decided that the source does not say it: "does not say" is right now, and worth half
        self.assertEqual(judge("absent", "", {}, gone="dropped")[:3], (True, 0.5, ""))
        self.assertEqual(paid(judge("absent", "", {}, gone="dropped")), 50)
        self.assertEqual(paid(judge("same", PINE, {}, gone="dropped")), 0)
        # readers who found the name in the source make "does not say" worth less; readers who did not can settle it
        self.assertAlmostEqual(judge("absent", "", {}, [PINE, PINE], gone="dropped").confidence, 0.25)
        self.assertEqual(judge("same", PINE, {}, ["", "", ""], gone="dropped")[:3], (False, 1.0, "readers"))
        # and it proves nothing about a reader
        self.assertIsNone(judge("same", PINE, {}, gone="dropped").proof)

    def test_readers_can_settle_that_a_name_is_not_there_but_never_that_one_is(self):
        self.assertEqual(judge("absent", "", {}, ["", "", ""])[:3], (True, 1.0, "readers"))
        # three readers found the spruce in the source: we are much less sure, and only an editor can add the fact
        outcome = judge("other", SPRUCE, {}, [SPRUCE, SPRUCE, SPRUCE])
        self.assertEqual((outcome.right, outcome.settled), (False, ""))
        self.assertAlmostEqual(outcome.confidence, 1.8 / 5)
        self.assertEqual(paid(outcome), 0)

    def test_a_name_that_was_shown_beside_it_and_is_a_fact_now_is_right_too(self):
        both = {PINE: Stated(0.6), SPRUCE: Stated(0.4, editor=True)}
        self.assertEqual(judge("same", PINE, both)[:3], (True, 0.6, ""))
        self.assertEqual(judge("other", SPRUCE, both)[:3], (True, 1.0, "editor"))
        # "not any of these" is as wrong as the surest of them is sure
        self.assertEqual(judge("absent", "", both)[:3], (False, 1.0, "editor"))
        self.assertEqual(judge("other", FIR, both)[:3], (False, 1.0, "editor"))


class ProofTests(SimpleTestCase):
    """What proves a reader is judged by the release and the editors alone, so it never depends on other readers."""

    def test_only_questions_we_are_sure_of_count(self):
        for stated, gone, sure in (({PINE: Stated(0.8)}, "", True), ({PINE: Stated(0.6)}, "", False), ({}, "", True),
                                   ({PINE: Stated(0.4, editor=True)}, "", True), ({}, "editor", True), ({}, "dropped", False)):
            with self.subTest(stated=stated, gone=gone):
                self.assertEqual(judge("absent", "", stated, gone=gone).sure, sure)
        self.assertIsNone(judge("same", PINE, {PINE: Stated(0.6)}).proof)
        self.assertIs(judge("same", PINE, {PINE: Stated(0.8)}).proof, True)
        self.assertIs(judge("absent", "", {PINE: Stated(0.8)}).proof, False)
        self.assertIs(judge("absent", "", {}).proof, True)
        self.assertIsNone(judge("skip", "", {}).proof)

    def test_other_readers_do_not_change_it(self):
        against = judge("absent", "", {PINE: Stated(0.8)}, ["", "", ""])
        self.assertEqual((against.right, against.settled, against.proof), (True, "readers", False))
        with_them = judge("same", PINE, {PINE: Stated(0.8)}, ["", "", ""])
        self.assertEqual((with_them.right, with_them.proof), (False, True))

    def test_a_proven_reader_has_enough_sure_answers_nearly_all_right(self):
        for sure, right, proven in ((9, 9, False), (10, 9, True), (10, 8, False), (20, 18, True), (20, 17, False), (0, 0, False)):
            with self.subTest(sure=sure, right=right):
                self.assertEqual(rules.proven(sure, right, 10, 0.9), proven)


class WhyTests(SimpleTestCase):
    def test_why_the_points_changed(self):
        self.assertEqual(rules.why("updated", "", False), "updated")
        self.assertEqual(rules.why("release", "readers", False), "release")
        self.assertEqual(rules.why("", "readers", False), "readers")
        self.assertEqual(rules.why("", "editor", True), "updated")
        self.assertEqual(rules.why("", "", True), "release")
        self.assertEqual(rules.why("", "", False), "moved")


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
