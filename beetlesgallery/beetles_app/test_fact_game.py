"""
Fact Check: judging answers against the pages, and judging them again when the facts are updated
(fact_game_scores.py). What an answer earns, what a missed check costs, when a denial goes to the editors, and every
case in which the points must follow the facts: a removal, its undoing, a correction, an added fact or source, a new
release, other readers. The rules by themselves are in test_fact_game_rules.py, the pages in test_fact_game_pages.py.
The release here is made up.
"""
import io
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from beetlesgallery.beetles_app import fact_game, fact_game_rules as rules, fact_game_scores as scores, knowledge_edits as edits, knowledge_people
from beetlesgallery.beetles_app.models import (
    AreaGrant, FactGameAnswer, FactGameReader, KnowledgeComment, KnowledgeEdit, KnowledgeFact, KnowledgeOpenGroup, KnowledgeVote,
)
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, evidence, fact, small_release
from beetlesgallery.beetles_app.testing import make_taxon

WOOD, SCHEDL, RECORDS, UNSAFE = "doi:10.1234/wood", "doi:10.1234/schedl", "records:1", "web:unsafe"
PLANTS = {
    "gbif:1": ("Pinus radiata D.Don", "Pinaceae"), "gbif:3": ("Picea abies (L.) H.Karst.", "Pinaceae"),
    "gbif:4": ("Abies alba Mill.", "Pinaceae"), "gbif:5": ("Larix decidua Mill.", "Pinaceae"),
    "gbif:6": ("Quercus robur L.", "Fagaceae"), "gbif:7": ("Fagus sylvatica L.", "Fagaceae"),
    "gbif:8": ("Betula pendula Roth", "Betulaceae"), "gbif:9": ("Pinus L.", "Pinaceae"),
    "gbif:10": ("Ulmus glabra Huds.", "Ulmaceae"), "gbif:11": ("Acer campestre L.", "Sapindaceae"),
    "gbif:12": ("Tilia cordata Mill.", "Malvaceae"), "gbif:13": ("Sorbus aucuparia L.", "Rosaceae"),
}
COUNTRIES = {"MX": ("Mexico", "North America"), "US": ("United States", "North America"), "CA": ("Canada", "North America"),
             "DE": ("Germany", "Europe"), "FR": ("France", "Europe"), "IT": ("Italy", "Europe"), "JP": ("Japan", "Asia")}
ALBA, FAGUS, BETULA, PINE, SPRUCE = "Abies alba Mill.", "Fagus sylvatica L.", "Betula pendula Roth", "Pinus radiata D.Don", "Picea abies (L.) H.Karst."


def host(fact_id, plant, subject="species:T-1", predicate="has_host", **more):
    return fact(fact_id, predicate, subject=subject, object=plant, object_label=PLANTS[plant][0], relations="host", **more)


def place(fact_id, code, subject="species:T-1", **more):
    return fact(fact_id, "occurs_in", subject=subject, object=f"country:{code}", object_label=COUNTRIES[code][0], relations="recorded", **more)


def size(fact_id, low, high, subject="species:T-1", sex="female", **more):
    return fact(fact_id, "has_measurement", subject=subject, measurement=f"body_length|{sex}|None|{low}|{high}", **more)


def reading_release():
    """A made-up release with enough to ask about: three open species (genus Testus) and one of a closed genus.

    Of Testus unus (T-1): h1 a host we are sure of, with two works; h2 one we are less sure of; h3 a plant the release
    could not match; h4 "not a host"; h5 only in a database; h6 with a link that is not a web address; p1 a country;
    z1 a size. Of Testus duo (T-2), s4 is a whole genus of plants: no other genus is there to stand beside it.
    """
    tables = small_release()
    tables["nodes"] = [{"node_id": node, "node_type": "plant", "props": '{"gbif_family": "%s"}' % family} for node, (_, family) in PLANTS.items()]
    tables["species"] = [{"species_id": f"species:{one}", "name": name, "genus": name.split()[0], "tribe": tribe}
                         for one, name, tribe in (("T-1", "Testus unus", "Testini"), ("T-2", "Testus duo", "Testini"),
                                                  ("T-3", "Testus tres", "Testini"), ("O-1", "Otherus solus", "Otherini"))]
    tables["country_regions"] = [{"country_iso2": code, "country": name, "continent": continent} for code, (name, continent) in COUNTRIES.items()]
    tables["facts"] = [
        host("h1", "gbif:1", level="high", n_independent="2"),
        host("h2", "gbif:3"),
        fact("h3", "has_host", object="unmatched:plant:southern pines", object_label="southern pines", relations="host", level="low"),
        host("h4", "gbif:6", predicate="not_a_host"),
        host("h5", "gbif:5"),
        host("h6", "gbif:13"),
        place("p1", "MX"),
        size("z1", "2.0", "2.50", level="high"),
        host("s1", "gbif:4", "species:T-2"), host("s2", "gbif:7", "species:T-2"), host("s3", "gbif:8", "species:T-2"),
        host("s4", "gbif:9", "species:T-2"),
        place("q1", "DE", "species:T-2"), place("q2", "FR", "species:T-2"), place("q3", "IT", "species:T-2"),
        size("y1", "3.0", "3.5", "species:T-2"), size("y2", "4.0", "4.5", "species:T-2", sex="male"),
        host("t1", "gbif:6", "species:T-3"), host("t2", "gbif:10", "species:T-3"), host("t3", "gbif:11", "species:T-3"),
        place("r1", "US", "species:T-3"), place("r2", "CA", "species:T-3"),
        size("x1", "5.0", "6.0", "species:T-3"), size("x2", "1.0", "1.2", "species:T-3"),
        host("o1", "gbif:12", "species:O-1", level="high"), place("o2", "JP", "species:O-1"), size("o3", "7.0", "8.0", "species:O-1"),
    ]
    tables["evidence"] = [
        evidence("h1", WOOD), evidence("h1", SCHEDL, locator=""), evidence("h2", SCHEDL, locator="p. 40"), evidence("h3", WOOD),
        evidence("h4", WOOD), evidence("h5", RECORDS, source_kind="database record"), evidence("p1", WOOD, locator="p. 3"),
        evidence("h6", UNSAFE, source_kind="website", url="javascript:alert(1)", locator=""),
        evidence("z1", WOOD, locator="p. 5"),
        *(evidence(one, WOOD) for one in ("s1", "s2", "s4", "q1", "q2", "q3", "y1", "y2", "r1", "r2", "x1", "x2", "o1", "o2", "o3")),
        *(evidence(one, SCHEDL) for one in ("s3", "t1", "t2", "t3")),
    ]
    tables["sources"] = [
        {"source_id": WOOD, "citation": "Wood (1990). The Testus of the north. Journal of Made-up Beetles 1: 1-90", "year": "1990", "doi": "10.1234/wood", "url": "https://example.org/wood"},
        {"source_id": SCHEDL, "citation": "Schedl (1950). More Testus. Journal of Made-up Beetles 2: 1-50", "year": "1950", "doi": "10.1234/schedl", "url": "https://example.org/schedl"},
        {"source_id": RECORDS, "citation": "A database of records", "year": "", "doi": "", "url": "https://example.org/records"},
        {"source_id": UNSAFE, "citation": "A page", "year": "", "doi": "", "url": "javascript:alert(1)"},
    ]
    for table in ("edges", "conflicts", "conflict_links", "descriptions", "species_keys", "key_catalog", "size_estimates"):
        tables[table] = []
    return tables


WORK, BONUS, COST = 45, 15, -45.0   # the defaults: reading, settled your way, a check missed


def scored(row):
    """The points of an answer, as the database has them."""
    return FactGameAnswer.objects.get(pk=row.pk).points


def stands(row):
    """How an answer stands, as the database has it."""
    row = FactGameAnswer.objects.get(pk=row.pk)
    return row.right, row.settled, row.proof, row.points


@override_settings(FACTS_IN_BACKGROUND=False)
class ReadingCase(KnowledgeCase):
    """The made-up release with the genus Testus open, four players and an editor."""

    def setUp(self):
        super().setUp()
        make_taxon("T-3", scientific_name="Testus tres", genus="Testus", species="tres", tribe="Testini", subfamily="Scolytinae")
        make_taxon("O-1", scientific_name="Otherus solus", genus="Otherus", species="solus", tribe="Otherini", subfamily="Scolytinae")
        self.load(reading_release())
        KnowledgeOpenGroup.objects.create(subject="genus:Testus")
        users = get_user_model().objects
        self.anna, self.ben, self.carla, self.dana = (users.create_user(name, password="pw") for name in ("anna", "ben", "carla", "dana"))
        self.editor = users.create_user("editor", password="pw")
        AreaGrant.objects.create(user=self.editor, area="facts")
        scores._new_release()   # the game has seen this release
        self.made = 0

    # --- statements, as fact_game hands them out, but the ones the test wants ---

    def hand(self, player, fact_id="h1", source=WOOD, kind="real", says=""):
        """A statement about a fact with one of its sources. ``says``: another name, for a statement made up from it."""
        about = KnowledgeFact.objects.get(pk=fact_id)
        label = says or about.label
        found = KnowledgeFact.objects.filter(label=label).values("target", "group").first() or {"target": "", "group": ""}
        said = {"label": label, **found, "text": label}
        size = about.section == "size"
        key = fact_game._key(about.subject, about.section, source, about.aspect if size else "",
                             rules.name_keys(about.section, label, said["target"], said["group"])[0])
        return FactGameAnswer.objects.create(
            player=player, question=key, kind=kind, fact_id="" if kind == "made" else fact_id, subject=about.subject, section=about.section,
            predicate=about.predicate, source_id=source,
            shown={"name": "Testus unus", "statement": said, "citation": "Wood (1990)", "where": "p. 12", "link": "https://example.org/wood",
                   "source_kind": "paper", "aspect": about.aspect if size else "", "sex": about.sex if size else ""})

    def say(self, row, what, text=""):
        """Answer "yes", "no", "absent", "skip" or "no_access"."""
        return fact_game.answer(row.player, row.pk, what, text)[0]

    def ask(self, player, what, text="", **which):
        return self.say(self.hand(player, **which), what, text)

    def check(self, player, right=True):
        """One more check for this player, passed or missed: a made-up statement nobody else got."""
        self.made += 1
        name = "".join(chr(97 + int(digit)) for digit in f"{self.made:04d}")   # a species name has no digits
        return self.ask(player, "no" if right else "yes", kind="made", says=f"Plantus {name}us L.")

    def prove(self, *players):
        """Make proven readers: enough checks, all right."""
        least, _ = scores.trust()
        for player in players:
            for _ in range(least):
                self.check(player)
            self.assertTrue(FactGameReader.objects.get(pk=player.pk).proven)

    # --- what an editor does: saved, and then the game hears of it ---

    def update(self, kind, fact_id="", **what):
        about = edits.put_on([KnowledgeFact.objects.get(pk=fact_id)], keep_removed=True, fact=fact_id)[0] if fact_id else None
        with self.captureOnCommitCallbacks(execute=True):
            return edits.suggest(self.editor, kind, fact=about, **what)

    def undo(self, edit):
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(edits.undo([KnowledgeEdit.objects.select_related("fact").get(pk=edit.pk)], self.editor), [])

    def accept(self, edit):
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(edits.accept([KnowledgeEdit.objects.select_related("fact").get(pk=edit.pk)], self.editor), [])

    def add(self, label, source="https://doi.org/10.1234/wood", subject="species:T-1"):
        return self.update("add", subject=subject, predicate="has_host", typed={"label": label}, source=source)

    def settle(self, fact_id="h2", source="https://doi.org/10.1234/schedl"):
        """An editor confirms that this source says the fact."""
        return self.update("source", fact_id, source=source, where="p. 41")

    def totals(self, player):
        reader = FactGameReader.objects.get(pk=player.pk)
        return reader.answers, reader.checks, reader.checks_right, reader.points


class AnsweringTests(ReadingCase):
    def test_reading_a_fact_of_ours_pays_for_the_work_whatever_the_answer(self):
        rows = [self.ask(player, what, fact_id="h2", source=SCHEDL) for player, what in ((self.anna, "yes"), (self.ben, "no"), (self.carla, "absent"))]
        for row in rows:
            self.assertEqual(stands(row), (None, "", None, WORK))
            self.assertEqual((row.points_first, row.paid, row.why), (WORK, True, ""))
        self.assertEqual(len({row.question for row in rows}), 1)   # one statement: they read the same
        self.assertEqual(self.totals(self.anna), (1, 0, 0, WORK))

    def test_a_denial_goes_to_the_editors_as_a_question_on_the_facts_page(self):
        said_yes = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        absent = self.ask(self.ben, "absent", fact_id="h2", source=SCHEDL)
        other = self.ask(self.carla, "no", "  Abies alba,\n table 2 ", fact_id="h2", source=SCHEDL)
        bare = self.ask(self.dana, "no", fact_id="h2", source=SCHEDL)
        self.assertEqual([row.flag for row in (said_yes, absent, other, bare)], ["", "sent", "sent", "sent"])
        votes = {vote.user: (vote.fact_id, vote.agrees, vote.reason) for vote in KnowledgeVote.objects.all()}
        self.assertEqual(votes, {self.ben: ("h2", False, "not_in_source"), self.carla: ("h2", False, "other"),
                                 self.dana: ("h2", False, "not_in_source")})
        self.assertEqual([(note.user, note.text) for note in KnowledgeComment.objects.all()], [(self.carla, "The source says: Abies alba, table 2")])
        self.assertEqual((other.text, absent.text), ("Abies alba, table 2", ""))

    def test_a_made_up_statement_is_a_check(self):
        right, wrong = self.ask(self.anna, "no", kind="made", says=ALBA), self.ask(self.ben, "yes", kind="made", says=ALBA)
        self.assertEqual(stands(right), (True, "", True, WORK))
        self.assertEqual(stands(wrong), (False, "", False, COST))
        self.assertEqual(stands(self.ask(self.carla, "absent", kind="made", says=ALBA)), (True, "", True, WORK))
        self.assertEqual((right.question, right.fact_id, right.flag), (wrong.question, "", ""))
        self.assertFalse(KnowledgeVote.objects.exists())   # nothing is written to the facts
        self.assertEqual(self.totals(self.ben), (1, 1, 0, COST))

    def test_a_settled_fact_is_a_check_and_denying_it_is_no_flag(self):
        self.settle()
        yes, no = (self.ask(player, what, fact_id="h2", source=SCHEDL, kind="settled") for player, what in ((self.anna, "yes"), (self.ben, "absent")))
        self.assertEqual(stands(yes), (True, "editor", True, WORK))
        self.assertEqual(stands(no), (False, "editor", False, COST))
        self.assertEqual(no.flag, "")
        self.assertFalse(KnowledgeVote.objects.exists())   # the reader can still flag it after the result

    def test_a_fact_the_release_is_sure_of_is_a_check_that_costs_nothing(self):
        yes, no = (self.ask(player, what, kind="sure") for player, what in ((self.anna, "yes"), (self.ben, "no")))
        self.assertEqual(stands(yes), (True, "", True, WORK))
        self.assertEqual(stands(no), (False, "", False, 0))
        self.assertEqual(no.flag, "sent")   # the release can be wrong: it is a question about the fact all the same
        self.assertEqual(KnowledgeVote.objects.get().fact_id, "h1")

    def test_skipping_and_a_source_that_does_not_open_are_free_and_not_judged(self):
        for what, fact_id in (("skip", "h1"), ("no_access", "h2")):
            with self.subTest(what=what):
                row = self.ask(self.anna, what, "a note", fact_id=fact_id, source=SCHEDL)
                self.assertEqual((row.choice, row.right, row.confidence, row.points, row.points_first, row.text, row.flag), (what, None, None, 0, None, "", ""))
        self.assertFalse(FactGameReader.objects.filter(pk=self.anna.pk).exists())   # nothing to count
        self.check(self.anna)
        self.assertEqual(self.totals(self.anna), (1, 1, 1, WORK))   # and they are not among the answers

    def test_the_first_answer_stands(self):
        row = self.hand(self.anna, kind="made", says=ALBA)
        first = self.say(row, "no")
        again, new = fact_game.answer(self.anna, row.pk, "yes")
        self.assertEqual((again.choice, again.points, new), ("no", WORK, False))
        self.assertEqual(scored(first), WORK)
        self.assertEqual(self.totals(self.anna), (1, 1, 1, WORK))

    def test_nobody_answers_for_somebody_else_or_with_nonsense(self):
        row = self.hand(self.anna)
        with self.assertRaises(fact_game.Gone):
            fact_game.answer(self.ben, row.pk, "yes")
        for pick in ("7", "0", "same", "", "YES"):
            with self.subTest(pick=pick), self.assertRaises(knowledge_people.Refused):
                fact_game.answer(self.anna, row.pk, pick)
        self.assertEqual(FactGameAnswer.objects.get(pk=row.pk).choice, "")

    def test_a_note_is_kept_short(self):
        row = self.ask(self.anna, "no", "x" * 1000, fact_id="h2", source=SCHEDL)
        self.assertEqual(len(row.text), fact_game.LONGEST_NOTE)


class ClickingThroughTests(ReadingCase):
    """Whoever misses too many checks earns nothing, and their flags stay here, until the checks go well again."""

    def setUp(self):
        super().setUp()
        for right in (True, True, True, False, False):
            self.check(self.anna, right)

    def test_answers_earn_nothing_and_flags_are_held_while_the_checks_are_bad(self):
        self.assertEqual(self.totals(self.anna), (5, 5, 3, round(3 * WORK + 2 * COST, 2)))
        read = self.ask(self.anna, "no", "It says fir", fact_id="h2", source=SCHEDL)
        self.assertEqual((read.paid, read.points, read.points_first, read.flag, read.text), (False, 0, 0, "held", "It says fir"))
        self.assertFalse(KnowledgeVote.objects.exists())      # not sent: the denial is kept in the row
        self.assertFalse(KnowledgeComment.objects.exists())
        with self.assertRaises(knowledge_people.Refused):     # and no flag by hand from the game either
            fact_game.flag(self.anna, read.pk, "not_in_source")
        self.assertEqual(scored(self.check(self.anna)), 0)             # a check passed earns nothing yet
        self.assertEqual(scored(self.check(self.anna, False)), COST)   # one missed still costs

    def test_an_answer_that_earned_nothing_never_earns_later(self):
        read = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        self.settle()
        self.assertEqual(stands(read), (True, "editor", None, 0))   # no bonus either
        scores.rescore()
        self.assertEqual(scored(read), 0)

    def test_it_counts_again_once_the_checks_go_well(self):
        for _ in range(5):   # three of five right: five more right ones make eight of ten
            self.assertEqual(scored(self.check(self.anna)), 0)
        read = self.ask(self.anna, "absent", fact_id="h2", source=SCHEDL)
        self.assertEqual((read.paid, read.points, read.flag), (True, WORK, "sent"))
        self.assertEqual(scored(self.check(self.anna)), WORK)

    def test_the_first_few_checks_are_a_grace_period(self):
        for right in (False, False, False, False):
            self.check(self.ben, right)
        read = self.ask(self.ben, "no", fact_id="h2", source=SCHEDL)
        self.assertEqual((read.paid, read.points, read.flag), (True, WORK, "sent"))   # four checks: too few to tell

    @override_settings(GAME_SOURCE_CHECKS_GRACE=3, GAME_SOURCE_CHECKS_RIGHT=0.5, GAME_SOURCE_CHECKS_LAST=4, GAME_POINTS_SOURCE_READ=10,
                       GAME_POINTS_SOURCE_SETTLED=4)
    def test_the_numbers_are_settings(self):
        self.assertTrue(self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL).paid)   # of her last four, two were right
        self.assertEqual(scored(self.ask(self.ben, "yes", fact_id="h2", source=SCHEDL)), 10)
        self.assertEqual(scored(self.check(self.ben, False)), -10.0)
        self.settle()
        self.assertEqual(self.totals(self.ben), (2, 1, 0, round(14 - 10.0, 2)))


class UpdatedFactsTests(ReadingCase):
    """An editor's accepted update is the last word: the answers follow it at once. It can add points, never take any."""

    def setUp(self):
        super().setUp()
        self.yes, self.absent, self.no = self.ask(self.anna, "yes"), self.ask(self.ben, "absent"), self.ask(self.carla, "no")

    def points(self):
        return [scored(row) for row in (self.yes, self.absent, self.no)]

    def test_a_removal_and_its_undoing(self):
        self.assertEqual(self.points(), [WORK, WORK, WORK])
        removal = self.update("remove", "h1", note="The paper does not say so")
        self.assertEqual(self.points(), [WORK, WORK + BONUS, WORK + BONUS])   # those who denied it were right; nobody loses
        absent = FactGameAnswer.objects.get(pk=self.absent.pk)
        self.assertEqual((absent.right, absent.confidence, absent.settled, absent.why, absent.points_first), (True, 1.0, "editor", "updated", WORK))
        self.assertEqual(stands(self.yes), (False, "editor", None, WORK))
        self.assertEqual(self.totals(self.ben), (1, 0, 0, WORK + BONUS))
        self.undo(removal)
        self.assertEqual(self.points(), [WORK, WORK, WORK])   # as it was
        self.assertEqual(self.totals(self.ben), (1, 0, 0, WORK))
        self.accept(removal)
        self.assertEqual(self.points(), [WORK, WORK + BONUS, WORK + BONUS])

    def test_a_correction_to_another_name(self):
        correction = self.update("correct", "h1", typed={"label": "Betula pendula"}, note="It says birch")
        self.assertEqual(KnowledgeFact.objects.get(pk="h1").label, PINE)   # the release's row is never changed
        self.assertEqual(self.points(), [WORK, WORK + BONUS, WORK + BONUS])   # the source does not say pine, an editor says
        self.undo(correction)
        self.assertEqual(self.points(), [WORK, WORK, WORK])

    def test_a_correction_that_keeps_the_name_settles_it(self):
        self.update("correct", "h1", typed={"label": PINE, "aspect": "breeding host"}, note="How it uses the tree")
        self.assertEqual(self.points(), [WORK + BONUS, WORK, WORK])   # an editor looked at this fact: it is what it is
        self.assertEqual(stands(self.yes), (True, "editor", None, WORK + BONUS))

    def test_an_editor_who_confirms_the_source_settles_it(self):
        confirmed = self.settle("h1", "https://doi.org/10.1234/wood")
        self.assertEqual(self.points(), [WORK + BONUS, WORK, WORK])
        self.undo(confirmed)
        self.assertEqual(self.points(), [WORK, WORK, WORK])

    def test_another_source_settles_the_fact_for_that_source_only(self):
        asked = self.ask(self.dana, "yes", fact_id="h2", source=SCHEDL)
        self.update("source", "h2", source="https://doi.org/10.1234/wood")   # an editor found it in Wood
        self.assertEqual(stands(asked), (None, "", None, WORK))               # which says nothing about Schedl
        self.assertEqual(stands(self.ask(self.ben, "yes", fact_id="h2", source=WOOD)), (True, "editor", None, WORK + BONUS))

    def test_a_made_up_statement_that_an_editor_adds_as_a_fact(self):
        right, wrong = self.ask(self.dana, "no", kind="made", says=FAGUS), self.ask(self.ben, "yes", kind="made", says=FAGUS)
        self.assertEqual([scored(right), scored(wrong)], [WORK, COST])
        added = self.add("Fagus sylvatica")
        self.assertEqual([stands(right), stands(wrong)], [(False, "editor", None, WORK), (True, "editor", None, WORK + BONUS)])
        self.assertEqual(FactGameAnswer.objects.get(pk=wrong.pk).why, "updated")   # the cost is paid back, and more
        self.assertEqual(self.totals(self.ben), (2, 0, 0, 2 * WORK + BONUS))   # (his "absent" on h1 is another answer)
        self.undo(added)
        self.assertEqual([stands(right), stands(wrong)], [(True, "", True, WORK), (False, "", False, COST)])   # a check again

    def test_a_fact_added_with_another_source_changes_nothing_for_this_one(self):
        wrong = self.ask(self.ben, "yes", kind="made", says=FAGUS)
        added = self.add("Fagus sylvatica", source="https://doi.org/10.1234/schedl")
        self.assertEqual(scored(wrong), COST)
        self.update("source", added.fact_id, source="https://doi.org/10.1234/wood")   # and now this source says it too
        self.assertEqual(scored(wrong), WORK + BONUS)

    def test_a_settled_fact_that_is_removed_pays_the_denial_back(self):
        self.settle()
        yes, no = (self.ask(player, what, fact_id="h2", source=SCHEDL, kind="settled") for player, what in ((self.dana, "yes"), (self.ben, "no")))
        self.assertEqual([scored(yes), scored(no)], [WORK, COST])
        self.update("remove", "h2", note="Not there after all")
        self.assertEqual([stands(yes), stands(no)], [(False, "editor", None, WORK), (True, "editor", None, WORK + BONUS)])
        no = FactGameAnswer.objects.get(pk=no.pk)
        self.assertEqual((no.points_first, no.why), (COST, "updated"))

    def test_a_settled_fact_that_is_open_again_costs_nothing(self):
        confirmed = self.settle()
        no = self.ask(self.ben, "no", fact_id="h2", source=SCHEDL, kind="settled")
        self.assertEqual(scored(no), COST)
        self.undo(confirmed)
        self.assertEqual(stands(no), (None, "", None, WORK))

    def test_a_fact_that_is_settled_after_it_was_a_check_that_costs_nothing_still_costs_nothing(self):
        no = self.ask(self.dana, "no", kind="sure")
        self.assertEqual(scored(no), 0)
        self.settle("h1", "https://doi.org/10.1234/wood")
        self.assertEqual(stands(no), (False, "editor", False, 0))   # never a later penalty

    def test_other_taxa_and_other_kinds_of_fact_do_not_matter(self):
        self.add("Abies alba", subject="species:T-3")
        self.update("remove", "p1", note="Never there")
        self.assertEqual(self.points(), [WORK, WORK, WORK])

    def test_statements_handed_out_before_an_update_are_handed_out_anew(self):
        waiting, elsewhere = self.hand(self.dana), self.hand(self.dana, fact_id="s1")
        self.update("remove", "h1", note="x")
        self.assertFalse(FactGameAnswer.objects.filter(pk=waiting.pk).exists())   # it showed a fact that is gone now
        self.assertTrue(FactGameAnswer.objects.filter(pk=elsewhere.pk).exists())
        with self.assertRaises(fact_game.Gone):
            self.say(waiting, "yes")


class NewReleaseTests(ReadingCase):
    def reload(self, change):
        tables = reading_release()
        change(tables)
        with self.captureOnCommitCallbacks(execute=True):
            self.load(tables, "v2")

    @staticmethod
    def without_h1(tables):
        tables["facts"] = [row for row in tables["facts"] if row["fact_id"] != "h1"]
        tables["evidence"] = [row for row in tables["evidence"] if row["fact_id"] != "h1"]

    def test_a_release_that_drops_the_fact_changes_nothing_for_who_read_it(self):
        yes, absent, waiting = self.ask(self.anna, "yes"), self.ask(self.ben, "absent"), self.hand(self.carla)
        self.reload(self.without_h1)
        self.assertEqual([stands(yes), stands(absent)], [(None, "", None, WORK), (None, "", None, WORK)])   # nobody decided anything
        self.assertEqual(FactGameAnswer.objects.get(pk=yes.pk).confidence, 0.5)
        self.assertFalse(FactGameAnswer.objects.filter(pk=waiting.pk).exists())   # handed out before the release

    def test_a_release_that_is_no_longer_sure_of_a_fact_takes_the_check_away(self):
        yes, no = self.ask(self.anna, "yes", kind="sure"), self.ask(self.ben, "no", kind="sure")
        self.assertEqual([stands(yes), stands(no)], [(True, "", True, WORK), (False, "", False, 0)])
        self.reload(lambda tables: tables["facts"][0].update(level="low"))
        self.assertEqual([stands(yes), stands(no)], [(None, "", None, WORK), (None, "", None, WORK)])
        self.assertEqual(FactGameAnswer.objects.get(pk=no.pk).why, "release")
        self.assertEqual(self.totals(self.ben), (1, 0, 0, WORK))

    def test_a_release_that_has_a_made_up_statement_as_a_fact_takes_the_check_away(self):
        wrong = self.ask(self.anna, "yes", kind="made", says=FAGUS)

        def with_beech(tables):
            tables["facts"].append(host("h9", "gbif:7"))
            tables["evidence"].append(evidence("h9", WOOD))
        self.reload(with_beech)
        self.assertEqual(stands(wrong), (None, "", None, WORK))   # we were wrong to call it made up

    def test_an_editors_removal_stays_the_last_word_when_the_release_follows_it(self):
        yes, no = self.ask(self.anna, "yes"), self.ask(self.ben, "no")
        self.update("remove", "h1", note="x")
        self.reload(self.without_h1)
        self.assertEqual(KnowledgeEdit.objects.get().status, "taken")
        self.assertEqual([stands(yes), stands(no)], [(False, "editor", None, WORK), (True, "editor", None, WORK + BONUS)])


@override_settings(GAME_TRUST_MIN_JUDGED=2)
class OtherReadersTests(ReadingCase):
    """A statement about h2, which the release is not sure of (0.6). Proven readers move it, and can settle it."""

    def setUp(self):
        super().setUp()
        self.mine = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        self.readers = [get_user_model().objects.create_user(f"reader{n}", password="pw") for n in range(4)]

    def read(self, reader, what, **more):
        return self.ask(reader, what, **{"fact_id": "h2", "source": SCHEDL, **more})

    def sure(self, row=None):
        return FactGameAnswer.objects.get(pk=(row or self.mine).pk).confidence

    def test_the_answers_of_readers_who_are_not_proven_do_not_count(self):
        self.read(self.ben, "yes")
        self.assertEqual(self.sure(), 0.6)
        self.read(self.carla, "absent")
        self.assertEqual(self.sure(), 0.48)   # but the denial is a question on the fact's page, and that counts half: 1.2 / 2.5

    def test_proven_readers_move_how_sure_we_are(self):
        self.prove(*self.readers[:2])
        self.read(self.readers[0], "yes")
        self.assertEqual(self.sure(), 0.7333)
        self.read(self.readers[1], "no")
        self.assertEqual(self.sure(), 0.55)        # their answer counts once, not also as a vote
        self.assertEqual(stands(self.mine), (None, "", None, WORK))

    def test_a_reader_never_moves_their_own_answer(self):
        self.prove(self.anna)
        self.assertEqual(self.sure(), 0.6)

    def test_a_reader_who_becomes_proven_counts_from_then_on_for_what_they_answered_before(self):
        self.read(self.ben, "yes")
        self.assertEqual(self.sure(), 0.6)
        self.prove(self.ben)
        self.assertEqual(self.sure(), 0.7333)
        for _ in range(2):   # and no longer when they stop being one
            self.check(self.ben, False)
        self.assertFalse(FactGameReader.objects.get(pk=self.ben.pk).proven)
        self.assertEqual(self.sure(), 0.6)

    def test_three_proven_readers_who_agree_settle_it_and_a_matching_answer_gets_the_bonus(self):
        self.prove(*self.readers)
        theirs = [self.read(reader, "yes") for reader in self.readers[:3]]
        mine = FactGameAnswer.objects.get(pk=self.mine.pk)
        self.assertEqual((mine.right, mine.confidence, mine.points, mine.settled, mine.why, mine.points_first), (True, 1.0, WORK + BONUS, "readers", "readers", WORK))
        # each of them has only two others, so far: not settled for them, but earns progressive agreement credit
        self.assertEqual(stands(theirs[0]), (None, "", None, 51.0))
        self.read(self.readers[3], "yes")
        self.assertEqual({stands(one) for one in theirs}, {(True, "readers", None, WORK + BONUS)})   # whenever they answered
        self.assertEqual(self.totals(self.anna), (1, 0, 0, WORK + BONUS))

    def test_proven_readers_can_settle_it_against_what_we_have(self):
        self.prove(*self.readers)
        theirs = [self.read(reader, "absent") for reader in self.readers[:3]]
        self.assertEqual(stands(self.mine), (False, "readers", None, WORK))   # no bonus, and nothing lost
        self.assertEqual(scored(self.read(self.dana, "no")), WORK + BONUS)
        self.assertIn(SPRUCE, [one.label for one in edits.facts_of(["species:T-1"])])   # the fact itself is as it was
        self.settle()   # until an editor decides: their word is the last
        self.assertEqual(stands(self.mine), (True, "editor", None, WORK + BONUS))
        self.assertEqual({scored(one) for one in theirs}, {WORK})

    def test_one_reader_in_four_who_differs_keeps_it_open(self):
        self.prove(*self.readers)
        for reader, what in zip(self.readers, ("yes", "yes", "yes", "absent")):
            self.read(reader, what)
        mine = FactGameAnswer.objects.get(pk=self.mine.pk)
        self.assertEqual((mine.settled, mine.confidence, mine.points), ("", 0.7, 48.6))   # open with net 3 vs 1 proven agreement credit

    def test_what_readers_settled_is_a_check_for_the_next_reader(self):
        self.prove(*self.readers)
        for reader in self.readers[:3]:
            self.read(reader, "yes")
        key = self.mine.question
        self.assertIs(fact_game._readers_settled(key, self.dana), True)
        self.assertIsNone(fact_game._readers_settled(key, self.readers[0]))   # two others, for one of the three
        no = self.read(self.dana, "no", kind="settled")
        self.assertEqual(stands(no), (False, "readers", None, COST))   # it costs, but only an editor's word proves a reader
        self.assertEqual(self.totals(self.dana), (1, 0, 0, COST))
        for _ in range(2):   # one of the three is no longer a proven reader: two do not settle it
            self.check(self.readers[0], False)
        self.assertEqual(stands(no), (None, "", None, WORK))
        self.assertEqual(FactGameAnswer.objects.get(pk=no.pk).why, "moved")

    def test_votes_on_the_page_count_half(self):
        knowledge_people.vote(KnowledgeFact.objects.get(pk="h2"), self.ben, "agree")
        self.assertEqual(scores.rescore(questions=[self.mine.question]), 1)
        self.assertEqual(self.sure(), 0.68)      # (1.2 + 0.5) / 2.5
        knowledge_people.vote(KnowledgeFact.objects.get(pk="h2"), self.carla, "question", "doubtful")
        scores.rescore()
        self.assertEqual(self.sure(), 0.5667)    # (1.2 + 0.5) / 3
        self.assertEqual(scored(self.mine), WORK)   # how sure we are never moves the points

    def test_nobody_counts_twice_and_never_for_themselves(self):
        self.prove(self.readers[0])
        self.read(self.readers[0], "absent")   # an answer that counts, and with it a question on the page
        knowledge_people.vote(KnowledgeFact.objects.get(pk="h2"), self.anna, "question", "not_in_source")   # my own
        scores.rescore()
        self.assertEqual(KnowledgeVote.objects.count(), 2)
        self.assertEqual(self.sure(), 0.4)   # 1.2 / (2 + 1)

    @override_settings(GAME_TRUST_MIN_JUDGED=10)
    def test_a_proven_reader_has_ten_checks_nine_in_ten_right(self):
        for _ in range(9):
            self.check(self.ben)
        self.read(self.ben, "yes")   # reading a fact of ours is no check
        self.assertEqual((self.totals(self.ben)[:3], FactGameReader.objects.get(pk=self.ben.pk).proven), ((10, 9, 9), False))
        self.ask(self.ben, "yes", kind="sure")   # h1: the release is sure of it
        ben = FactGameReader.objects.get(pk=self.ben.pk)
        self.assertEqual((ben.answers, ben.checks, ben.checks_right, ben.proven), (11, 10, 10, True))
        self.assertEqual(self.sure(), 0.7333)   # and their earlier answer counts now
        for _ in range(2):   # two missed: 10 of 12
            self.check(self.ben, False)
        self.assertFalse(FactGameReader.objects.get(pk=self.ben.pk).proven)
        self.assertEqual(self.sure(), 0.6)      # no longer


@override_settings(GAME_TRUST_MIN_JUDGED=2)
class AgainAndAgainTests(ReadingCase):
    def everything(self):
        rows = list(FactGameAnswer.objects.order_by("pk").values_list("pk", "right", "confidence", "settled", "proof", "paid", "flag", "points", "points_first", "why"))
        readers = list(FactGameReader.objects.order_by("pk").values_list("pk", "answers", "checks", "checks_right", "points", "proven"))
        return rows, readers

    def test_judging_again_changes_nothing_however_often_and_in_whatever_order(self):
        self.prove(self.carla, self.dana)
        asked = [self.ask(self.anna, "yes"), self.ask(self.ben, "absent"), self.ask(self.carla, "no", "something"),
                 self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL), self.ask(self.carla, "yes", fact_id="h2", source=SCHEDL),
                 self.ask(self.dana, "absent", fact_id="h2", source=SCHEDL), self.ask(self.ben, "skip", fact_id="p1"),
                 self.ask(self.dana, "yes", fact_id="p1", kind="made", says="Germany"), self.ask(self.anna, "no", kind="made", says=ALBA),
                 self.ask(self.ben, "yes", kind="made", says=ALBA)]
        self.add("Abies alba")
        self.update("remove", "h1", note="x")
        knowledge_people.vote(KnowledgeFact.objects.get(pk="h2"), self.ben, "agree")
        scores.rescore()
        before = self.everything()
        for again in (
                lambda: scores.rescore(), lambda: scores.rescore("updated", subjects=["species:T-1"]),
                lambda: scores.rescore(players=[self.dana.pk, self.anna.pk]), lambda: scores.rescore(questions=[asked[3].question]),
                lambda: scores.rescore(facts=["h1"]), lambda: scores.rescore("release"), lambda: scores.count_again([self.ben.pk, self.carla.pk]),
                lambda: call_command("recompute_game_scores", stdout=io.StringIO())):
            self.assertFalse(again())
            self.assertEqual(self.everything(), before)

    def test_totals_are_counted_from_the_answers(self):
        self.check(self.anna)
        FactGameReader.objects.filter(pk=self.anna.pk).update(points=5000, answers=70, checks=70, checks_right=70, proven=True)
        FactGameAnswer.objects.filter(player=self.anna).update(points=5000)
        scores.rescore(players=[self.anna.pk])
        self.assertEqual(self.totals(self.anna), (1, 1, 1, WORK))
        self.assertFalse(FactGameReader.objects.get(pk=self.anna.pk).proven)

    def test_the_nightly_run_judges_every_answer_again(self):
        row = self.check(self.anna)
        FactGameAnswer.objects.filter(pk=row.pk).update(points=1, right=False)
        out = io.StringIO()
        call_command("recompute_game_scores", stdout=out)
        self.assertIn("Fact Check: 1 answer changed.", out.getvalue())
        self.assertEqual(stands(row), (True, "", True, WORK))

    def test_count_again_updates_player_score_without_global_advisory_lock(self):
        from beetlesgallery.beetles_app import game_scoring
        from beetlesgallery.beetles_app.models import PlayerScore

        with mock.patch.object(game_scoring, "sync_player_scores", side_effect=AssertionError("should not grab global lock")):
            self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        self.assertEqual(PlayerScore.objects.get(player=self.anna).score, WORK)


class HookTests(ReadingCase):
    """knowledge_edits.refresh tells the game. It must be next to free when nobody answered, and never in the way."""

    def test_an_update_when_nobody_answered_costs_two_small_queries(self):
        many = [f"species:{n}" for n in range(3000)]   # a sheet with thousands of updates is accepted in one go
        scores._after_update(many)                       # (the first time it notes which release there is)
        with CaptureQueriesContext(connection) as queries:
            scores._after_update(many)
        self.assertLessEqual(len(queries), 2, [query["sql"][:80] for query in queries])

    def test_accepting_an_update_asks_the_game_once_after_it_is_saved(self):
        self.update("remove", "h2", note="x")   # so that the release is known
        with self.captureOnCommitCallbacks() as waiting:
            removal = edits.suggest(self.editor, "remove", fact=edits.put_on([KnowledgeFact.objects.get(pk="h1")], fact="h1")[0], note="x")
        self.assertEqual(removal.status, "accepted")
        with CaptureQueriesContext(connection) as queries:
            for callback in waiting:
                callback()
        self.assertLessEqual(len(queries), 2, [query["sql"][:80] for query in queries])

    def test_the_game_can_never_break_an_editors_action(self):
        self.ask(self.anna, "yes")
        with mock.patch.object(scores, "rescore", side_effect=RuntimeError("no")), self.assertLogs(scores.logger, "ERROR"):
            removal = self.update("remove", "h1", note="x")
        self.assertEqual(removal.status, "accepted")
        self.assertNotIn("h1", [one.pk for one in edits.facts_of(["species:T-1"])])
        with self.assertLogs(scores.logger, "ERROR"):
            scores.facts_changed(None)   # whatever it is handed

    def test_judging_again_when_there_is_nothing_to_judge_is_one_query(self):
        with self.assertNumQueries(1):
            self.assertEqual(scores.rescore("updated", subjects=[f"species:{n}" for n in range(3000)]), 0)
