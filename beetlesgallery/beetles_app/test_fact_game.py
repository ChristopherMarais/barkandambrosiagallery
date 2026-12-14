"""
Check the Source: judging answers against the pages, and judging them again when the facts are updated
(fact_game_scores.py). Every case in which an answer's points must follow the facts: a removal, its undoing, a
correction, an added fact or source, a new release, other readers, votes. The rules by themselves are in
test_fact_game_rules.py, the pages in test_fact_game_pages.py. The release here is made up.
"""
import io
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from beetlesgallery.beetles_app import fact_game, fact_game_scores as scores, knowledge_edits as edits, knowledge_people
from beetlesgallery.beetles_app.models import AreaGrant, FactGameAnswer, FactGameReader, KnowledgeEdit, KnowledgeFact, KnowledgeOpenGroup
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


def scored(row):
    """How an answer stands, as the database has it."""
    row = FactGameAnswer.objects.get(pk=row.pk)
    return row.right, row.confidence, row.points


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

    # --- questions, as fact_game hands them out, but with the names the test wants ---

    def option(self, section, label):
        found = KnowledgeFact.objects.filter(label=label).values("target", "group").first() or {"target": "", "group": ""}
        return {"label": label, **found, "text": label}

    def hand(self, player, fact_id="h1", source=WOOD, wrong=(ALBA, FAGUS), decoy=False, subject="species:T-1"):
        """A question about a fact with one of its sources, beside these wrong names. A decoy has only the wrong ones."""
        about = KnowledgeFact.objects.get(pk=fact_id)
        names = list(wrong) if decoy else [about.label, *wrong]
        key = fact_game._key("decoy", subject, about.section, source, *sorted(names)) if decoy else fact_game._key(fact_id, source)
        size = about.section == "size"
        return FactGameAnswer.objects.create(
            player=player, question=key, fact_id="" if decoy else fact_id, subject=subject, section=about.section, predicate=about.predicate,
            source_id=source, decoy=decoy,
            shown={"name": "Testus unus", "options": [self.option(about.section, name) for name in names], "ours": "" if decoy else about.label,
                   "citation": "Wood (1990)", "where": "p. 12", "link": "https://example.org/wood", "kind": "paper",
                   "aspect": about.aspect if size else "", "sex": about.sex if size else ""})

    def say(self, row, what):
        """Answer with a name that was shown, or "absent", "skip", "no_access"."""
        labels = [option["label"] for option in row.shown["options"]]
        return fact_game.answer(row.player, row.pk, str(labels.index(what)) if what in labels else what)[0]

    def ask(self, player, what, **which):
        return self.say(self.hand(player, **which), what)

    def prove(self, *players):
        """Make proven readers: enough right answers on questions we are sure of (decoys, here)."""
        least, _ = scores.trust()
        for player in players:
            for _ in range(least):
                self.made += 1
                self.ask(player, "absent", decoy=True, wrong=[f"Plantus numero{self.made} L.", f"Plantus alter{self.made} L.", f"Plantus tertius{self.made} L."])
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

    def totals(self, player):
        reader = FactGameReader.objects.get(pk=player.pk)
        return reader.judged, reader.right, reader.points


class AnsweringTests(ReadingCase):
    def test_an_answer_is_judged_and_paid_when_it_is_given(self):
        same, absent, other = self.ask(self.anna, PINE), self.ask(self.ben, "absent"), self.ask(self.carla, ALBA)
        self.assertEqual([one.choice for one in (same, absent, other)], ["same", "absent", "other"])
        self.assertEqual(scored(same), (True, 0.8, 80))        # we are fairly sure of h1: most of the hundred
        self.assertEqual(scored(absent), (False, 0.8, -140))   # and saying otherwise costs more than agreeing earns
        self.assertEqual(scored(other), (False, 0.8, -140))
        self.assertEqual((same.points_first, same.settled, same.sure, same.proof, same.why), (80, "", True, True, ""))
        self.assertEqual(self.totals(self.anna), (1, 1, 80))
        self.assertEqual(self.totals(self.ben), (1, 0, -140))

    def test_a_fact_we_are_less_sure_of_pays_less_and_costs_little(self):
        self.assertEqual(scored(self.ask(self.anna, SPRUCE, fact_id="h2", source=SCHEDL)), (True, 0.6, 60))
        absent = self.ask(self.ben, "absent", fact_id="h2", source=SCHEDL)
        self.assertEqual(scored(absent), (False, 0.6, -46.67))
        self.assertEqual((absent.sure, absent.proof), (False, None))   # and it says nothing about the reader

    def test_a_decoy_is_right_when_no_name_is_picked(self):
        right, wrong = (self.ask(player, what, decoy=True, wrong=(ALBA, FAGUS, BETULA)) for player, what in ((self.anna, "absent"), (self.ben, ALBA)))
        self.assertEqual(scored(right), (True, 0.9, 90))
        self.assertEqual(scored(wrong), (False, 0.9, -186.67))
        self.assertEqual((right.question, right.fact_id), (wrong.question, ""))   # one question: the same names

    def test_skipping_and_a_source_that_does_not_open_are_free_and_not_judged(self):
        for what in ("skip", "no_access"):
            with self.subTest(what=what):
                row = self.ask(self.anna, what, fact_id="h1" if what == "skip" else "h2", source=WOOD if what == "skip" else SCHEDL)
                self.assertEqual((row.choice, row.right, row.confidence, row.points, row.points_first), (what, None, None, 0, None))
        self.assertFalse(FactGameReader.objects.filter(pk=self.anna.pk).exists())   # nothing to count
        self.ask(self.anna, "absent", decoy=True, wrong=(ALBA, FAGUS, BETULA))
        self.assertEqual(self.totals(self.anna), (1, 1, 90))   # and they stay out of the accuracy

    def test_the_first_answer_stands(self):
        row = self.hand(self.anna)
        first = self.say(row, PINE)
        again, new = fact_game.answer(self.anna, row.pk, "absent")
        self.assertEqual((again.choice, again.points, new), ("same", 80, False))
        self.assertEqual(scored(first), (True, 0.8, 80))
        self.assertEqual(self.totals(self.anna), (1, 1, 80))

    def test_nobody_answers_for_somebody_else_or_with_nonsense(self):
        row = self.hand(self.anna)
        with self.assertRaises(fact_game.Gone):
            fact_game.answer(self.ben, row.pk, "0")
        for pick in ("7", "-1", "same", "", "1.5"):
            with self.subTest(pick=pick), self.assertRaises(knowledge_people.Refused):
                fact_game.answer(self.anna, row.pk, pick)
        self.assertEqual(FactGameAnswer.objects.get(pk=row.pk).choice, "")


class UpdatedFactsTests(ReadingCase):
    """An editor's accepted update is the last word: the answers follow it, at once and in full."""

    def setUp(self):
        super().setUp()
        self.same, self.absent, self.other = self.ask(self.anna, PINE), self.ask(self.ben, "absent"), self.ask(self.carla, ALBA)

    def points(self):
        return [scored(row)[2] for row in (self.same, self.absent, self.other)]

    def test_a_removal_and_its_undoing(self):
        removal = self.update("remove", "h1", note="The paper does not say so")
        self.assertEqual(self.points(), [-233.33, 100, -233.33])   # "does not say" is right now, and settled
        same = FactGameAnswer.objects.get(pk=self.same.pk)
        self.assertEqual((same.right, same.confidence, same.settled, same.why, same.points_first), (False, 1.0, "editor", "updated", 80))
        self.assertEqual(self.totals(self.anna), (1, 0, -233.33))
        self.assertEqual(self.totals(self.ben), (1, 1, 100))
        self.undo(removal)
        self.assertEqual(self.points(), [80, -140, -140])   # as it was
        self.assertEqual(self.totals(self.anna), (1, 1, 80))
        self.accept(removal)
        self.assertEqual(self.points(), [-233.33, 100, -233.33])

    def test_a_correction_to_a_name_that_was_not_shown(self):
        self.update("correct", "h1", typed={"label": "Betula pendula"}, note="It says birch")
        self.assertEqual(KnowledgeFact.objects.get(pk="h1").label, PINE)   # the release's row is never changed
        self.assertEqual(self.points(), [-233.33, 100, -233.33])            # nothing that was shown is right any more
        self.assertEqual(FactGameAnswer.objects.get(pk=self.absent.pk).settled, "editor")

    def test_a_correction_to_a_name_that_was_shown(self):
        correction = self.update("correct", "h1", typed={"label": "Abies alba"}, note="It says fir")
        self.assertEqual(self.points(), [-233.33, -233.33, 100])   # the one who picked the fir was right all along
        self.undo(correction)
        self.assertEqual(self.points(), [80, -140, -140])

    def test_a_correction_that_keeps_the_name_settles_it(self):
        self.update("correct", "h1", typed={"label": PINE, "aspect": "breeding host"}, note="How it uses the tree")
        self.assertEqual(self.points(), [100, -233.33, -233.33])   # an editor looked at this fact: it is what it is

    def test_an_added_fact_that_was_shown_as_a_wrong_name(self):
        added = self.add("Abies alba")
        self.assertEqual(self.points(), [80, -233.33, 100])   # two names are right now; the new one is an editor's
        self.assertEqual(FactGameAnswer.objects.get(pk=self.other.pk).why, "updated")
        self.undo(added)
        self.assertEqual(self.points(), [80, -140, -140])

    def test_a_fact_added_with_another_source_changes_nothing_for_this_one(self):
        self.add("Abies alba", source="https://doi.org/10.1234/schedl")
        self.assertEqual(self.points(), [80, -140, -140])

    def test_another_source_for_a_fact(self):
        added = self.add("Abies alba", source="https://doi.org/10.1234/schedl")
        self.update("source", added.fact_id, source="https://doi.org/10.1234/wood")   # and now this source says it too
        self.assertEqual(self.points(), [80, -233.33, 100])

    def test_another_source_settles_the_fact_for_that_source_only(self):
        asked = self.ask(self.dana, SPRUCE, fact_id="h2", source=SCHEDL)
        self.assertEqual(scored(asked), (True, 0.6, 60))
        self.update("source", "h2", source="https://doi.org/10.1234/wood")   # an editor found it in Wood
        self.assertEqual(scored(asked), (True, 0.6, 60))                      # which says nothing about Schedl
        with_wood = self.ask(self.dana, SPRUCE, fact_id="h2", source=WOOD, wrong=(ALBA, BETULA))
        self.assertEqual(scored(with_wood), (True, 1.0, 100))

    def test_a_decoy_that_became_true(self):
        right, wrong = (self.ask(player, what, decoy=True, wrong=(ALBA, FAGUS, BETULA)) for player, what in ((self.dana, "absent"), (self.ben, FAGUS)))
        self.assertEqual([scored(right)[2], scored(wrong)[2]], [90, -186.67])
        added = self.add("Fagus sylvatica")
        self.assertEqual([scored(right)[2], scored(wrong)[2]], [-233.33, 100])
        self.undo(added)
        self.assertEqual([scored(right)[2], scored(wrong)[2]], [90, -186.67])   # a decoy again

    def test_other_taxa_and_other_kinds_of_fact_do_not_matter(self):
        self.add("Abies alba", subject="species:T-3")
        self.update("remove", "p1", note="Never there")
        self.assertEqual(self.points(), [80, -140, -140])

    def test_questions_handed_out_before_an_update_are_asked_anew(self):
        waiting, elsewhere = self.hand(self.dana), self.hand(self.dana, fact_id="s1", subject="species:T-2", wrong=(PINE, BETULA))
        self.update("remove", "h1", note="x")
        self.assertFalse(FactGameAnswer.objects.filter(pk=waiting.pk).exists())   # it showed a name that is gone now
        self.assertTrue(FactGameAnswer.objects.filter(pk=elsewhere.pk).exists())
        with self.assertRaises(fact_game.Gone):
            self.say(waiting, PINE)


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

    def test_a_release_that_drops_the_fact_costs_nobody(self):
        same, absent, waiting = self.ask(self.anna, PINE), self.ask(self.ben, "absent"), self.hand(self.carla)
        self.reload(self.without_h1)
        self.assertEqual(scored(same), (False, 0.5, 0))    # nobody decided that the source does not say it
        self.assertEqual(scored(absent), (True, 0.5, 50))
        same = FactGameAnswer.objects.get(pk=same.pk)
        self.assertEqual((same.why, same.points_first, same.sure, same.proof), ("release", 80, False, None))
        self.assertEqual(self.totals(self.anna), (1, 0, 0))
        self.assertFalse(FactGameAnswer.objects.filter(pk=waiting.pk).exists())   # handed out before the release

    def test_a_release_that_is_surer_or_less_sure_of_the_fact(self):
        same, absent = self.ask(self.anna, PINE), self.ask(self.ben, "absent")
        self.reload(lambda tables: tables["facts"][0].update(level="low"))
        self.assertEqual([scored(same), scored(absent)], [(True, 0.4, 40), (False, 0.4, 0)])

    def test_a_release_that_no_longer_has_the_source_for_the_fact(self):
        same = self.ask(self.anna, PINE)
        self.reload(lambda tables: tables["evidence"].pop(0))   # h1 still has Schedl, but not Wood
        self.assertEqual(scored(same), (False, 0.5, 0))

    def test_an_editors_removal_stays_the_last_word_when_the_release_follows_it(self):
        same = self.ask(self.anna, PINE)
        self.update("remove", "h1", note="x")
        self.reload(self.without_h1)
        self.assertEqual(KnowledgeEdit.objects.get().status, "taken")
        self.assertEqual(scored(same), (False, 1.0, -233.33))


@override_settings(GAME_TRUST_MIN_JUDGED=2)
class OtherReadersTests(ReadingCase):
    """A question about h2, which the release is not sure of (0.6). Proven readers move it, and can settle it."""

    def setUp(self):
        super().setUp()
        self.mine = self.ask(self.anna, SPRUCE, fact_id="h2", source=SCHEDL)
        self.readers = [get_user_model().objects.create_user(f"reader{n}", password="pw") for n in range(4)]

    def read(self, reader, what, **more):
        return self.ask(reader, what, **{"fact_id": "h2", "source": SCHEDL, **more})

    def test_readers_who_are_not_proven_change_nothing(self):
        self.read(self.ben, SPRUCE)
        self.read(self.carla, "absent")
        self.assertEqual(scored(self.mine), (True, 0.6, 60))

    def test_proven_readers_move_how_sure_we_are(self):
        self.prove(*self.readers[:2])
        self.read(self.readers[0], SPRUCE)
        self.assertEqual(scored(self.mine), (True, 0.7333, 73.33))
        mine = FactGameAnswer.objects.get(pk=self.mine.pk)
        self.assertEqual((mine.why, mine.points_first, mine.settled), ("moved", 60, ""))
        self.read(self.readers[1], "absent")
        self.assertEqual(scored(self.mine), (True, 0.55, 55))
        self.assertEqual(self.totals(self.anna), (1, 1, 55))

    def test_a_reader_never_moves_their_own_answer(self):
        self.prove(self.anna)
        self.assertEqual(scored(self.mine), (True, 0.6, 60))

    def test_a_reader_who_becomes_proven_counts_from_then_on_for_what_they_answered_before(self):
        self.read(self.ben, SPRUCE)
        self.assertEqual(scored(self.mine), (True, 0.6, 60))
        self.prove(self.ben)
        self.assertEqual(scored(self.mine), (True, 0.7333, 73.33))

    def test_three_proven_readers_who_agree_settle_it(self):
        self.prove(*self.readers)
        theirs = [self.read(reader, SPRUCE) for reader in self.readers[:3]]
        mine = FactGameAnswer.objects.get(pk=self.mine.pk)
        self.assertEqual((mine.right, mine.confidence, mine.points, mine.settled, mine.why), (True, 1.0, 100, "readers", "readers"))
        # each of them has only two others, so far: not settled for them, but surer
        self.assertEqual(scored(theirs[0]), (True, 0.8, 80))
        self.read(self.readers[3], SPRUCE)
        self.assertEqual({scored(one) for one in theirs}, {(True, 1.0, 100)})   # paid in full, whenever they answered

    def test_proven_readers_can_settle_it_against_what_we_have(self):
        self.prove(*self.readers)
        for reader in self.readers[:3]:
            self.read(reader, "absent")
        mine = FactGameAnswer.objects.get(pk=self.mine.pk)
        self.assertEqual((mine.right, mine.points, mine.settled), (False, -233.33, "readers"))
        self.assertIn(SPRUCE, [one.label for one in edits.facts_of(["species:T-1"])])   # the fact itself is as it was
        # until an editor decides: their word is the last
        self.update("source", "h2", source="https://doi.org/10.1234/schedl", where="p. 41")
        self.assertEqual(scored(self.mine), (True, 1.0, 100))
        self.assertEqual(FactGameAnswer.objects.get(pk=self.mine.pk).settled, "editor")

    def test_one_reader_in_four_who_differs_keeps_it_open(self):
        self.prove(*self.readers)
        for reader, what in zip(self.readers, (SPRUCE, SPRUCE, SPRUCE, "absent")):
            self.read(reader, what)
        mine = FactGameAnswer.objects.get(pk=self.mine.pk)
        self.assertEqual((mine.settled, mine.confidence), ("", 0.7))   # (1.2 + 3) / (2 + 3 + 1)

    def test_readers_who_saw_other_names_beside_it_count_for_the_same_question(self):
        self.prove(*self.readers[:1])
        other = self.read(self.readers[0], SPRUCE, wrong=(BETULA, "Ulmus glabra Huds."))
        self.assertEqual(other.question, self.mine.question)
        self.assertEqual(scored(self.mine), (True, 0.7333, 73.33))

    def test_votes_on_the_page_count_half(self):
        knowledge_people.vote(KnowledgeFact.objects.get(pk="h2"), self.ben, "agree")
        self.assertEqual(scores.rescore(questions=[self.mine.question]), 1)
        self.assertEqual(scored(self.mine), (True, 0.68, 68))      # (1.2 + 0.5) / 2.5
        knowledge_people.vote(KnowledgeFact.objects.get(pk="h2"), self.carla, "question", "doubtful")
        scores.rescore()
        self.assertEqual(scored(self.mine), (True, 0.5667, 56.67))   # (1.2 + 0.5) / 3

    def test_nobody_counts_twice_and_never_for_themselves(self):
        self.prove(self.readers[0])
        self.read(self.readers[0], "absent")
        for voter in (self.anna, self.readers[0]):   # my own vote, and that of a reader whose answer counts already
            knowledge_people.vote(KnowledgeFact.objects.get(pk="h2"), voter, "question", "not_in_source")
        scores.rescore()
        self.assertEqual(scored(self.mine), (True, 0.4, 40))   # 1.2 / (2 + 1)

    @override_settings(GAME_TRUST_MIN_JUDGED=10)
    def test_a_proven_reader_has_ten_sure_answers_nine_in_ten_right(self):
        for n in range(9):
            self.ask(self.ben, "absent", decoy=True, wrong=[f"Plantus numero{n} L.", f"Plantus alter{n} L.", f"Plantus tertius{n} L."])
        self.read(self.ben, SPRUCE)   # right, but not one we are sure of
        self.assertEqual((FactGameReader.objects.get(pk=self.ben.pk).sure, FactGameReader.objects.get(pk=self.ben.pk).proven), (9, False))
        self.ask(self.ben, PINE)      # h1: we are sure of it
        ben = FactGameReader.objects.get(pk=self.ben.pk)
        self.assertEqual((ben.judged, ben.sure, ben.sure_right, ben.proven), (11, 10, 10, True))
        self.assertEqual(scored(self.mine), (True, 0.7333, 73.33))   # and their earlier answer counts now
        for n in (20, 21):   # two wrong ones: 10 of 12
            self.ask(self.ben, f"Plantus numero{n} L.", decoy=True, wrong=[f"Plantus numero{n} L.", f"Plantus alter{n} L.", f"Plantus tertius{n} L."])
        self.assertFalse(FactGameReader.objects.get(pk=self.ben.pk).proven)
        self.assertEqual(scored(self.mine), (True, 0.6, 60))         # no longer


@override_settings(GAME_TRUST_MIN_JUDGED=2)
class AgainAndAgainTests(ReadingCase):
    def everything(self):
        rows = list(FactGameAnswer.objects.order_by("pk").values_list("pk", "right", "confidence", "settled", "sure", "proof", "points", "points_first", "why"))
        readers = list(FactGameReader.objects.order_by("pk").values_list("pk", "judged", "right", "sure", "sure_right", "points", "proven"))
        return rows, readers

    def test_judging_again_changes_nothing_however_often_and_in_whatever_order(self):
        self.prove(self.carla, self.dana)
        asked = [self.ask(self.anna, PINE), self.ask(self.ben, "absent"), self.ask(self.carla, ALBA),
                 self.ask(self.anna, SPRUCE, fact_id="h2", source=SCHEDL), self.ask(self.carla, SPRUCE, fact_id="h2", source=SCHEDL),
                 self.ask(self.dana, "absent", fact_id="h2", source=SCHEDL), self.ask(self.ben, "skip", fact_id="p1", wrong=("Germany", "France")),
                 self.ask(self.dana, "Germany", fact_id="p1", wrong=("Germany", "France"))]
        self.add("Abies alba")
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
        self.ask(self.anna, PINE)
        FactGameReader.objects.filter(pk=self.anna.pk).update(points=5000, judged=70, right=70, sure=70, sure_right=70, proven=True)
        FactGameAnswer.objects.filter(player=self.anna).update(points=5000)
        scores.rescore(players=[self.anna.pk])
        self.assertEqual(self.totals(self.anna), (1, 1, 80))
        self.assertFalse(FactGameReader.objects.get(pk=self.anna.pk).proven)

    def test_the_nightly_run_judges_every_answer_again(self):
        row = self.ask(self.anna, PINE)
        FactGameAnswer.objects.filter(pk=row.pk).update(points=1, right=False)
        out = io.StringIO()
        call_command("recompute_game_scores", stdout=out)
        self.assertIn("Check the Source: 1 answer changed.", out.getvalue())
        self.assertEqual(scored(row), (True, 0.8, 80))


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
        self.ask(self.anna, PINE)
        with mock.patch.object(scores, "rescore", side_effect=RuntimeError("no")), self.assertLogs(scores.logger, "ERROR"):
            removal = self.update("remove", "h1", note="x")
        self.assertEqual(removal.status, "accepted")
        self.assertNotIn("h1", [one.pk for one in edits.facts_of(["species:T-1"])])
        with self.assertLogs(scores.logger, "ERROR"):
            scores.facts_changed(None)   # whatever it is handed

    def test_judging_again_when_there_is_nothing_to_judge_is_one_query(self):
        with self.assertNumQueries(1):
            self.assertEqual(scores.rescore("updated", subjects=[f"species:{n}" for n in range(3000)]), 0)
