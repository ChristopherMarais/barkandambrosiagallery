"""
Check the Source: which questions are handed out, the page, and what it posts (fact_game.py, fact_game_views.py).
Signed-in players only; nothing anywhere until a release is loaded and a group is opened; a question never gives away
which name we have; one answer per question; flags go to the fact's page. Judging is in test_fact_game.py.
"""
import re
from unittest import mock

from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from beetlesgallery.beetles_app import fact_game, fact_game_scores as scores
from beetlesgallery.beetles_app.models import FactGameAnswer, FactGameReader, KnowledgeComment, KnowledgeFact, KnowledgeOpenGroup, KnowledgeVote
from beetlesgallery.beetles_app.test_fact_game import ALBA, BETULA, FAGUS, PINE, SCHEDL, SPRUCE, WOOD, ReadingCase, scored
from beetlesgallery.beetles_app.testing import PageBehaviourCase

ASKABLE = {"h1", "h2", "p1", "z1", "s1", "s2", "s3", "q1", "q2", "q3", "y1", "y2", "t1", "t2", "t3", "r1", "r2", "x1", "x2"}
PAGES = ("fact_game", "fact_game_next", "fact_game_answer", "fact_game_flag")


def no_decoys():
    return mock.patch.object(fact_game.random, "random", return_value=0.99)


def only_decoys():
    return mock.patch.object(fact_game.random, "random", return_value=0.0)


class PickingTests(ReadingCase):
    def everything(self, player, focus=""):
        """Ask until nothing is left: every question this player can get."""
        rows = []
        for _ in range(60):
            row = fact_game.next_question(player, focus)
            if row is None:
                break
            rows.append(fact_game.answer(player, row.pk, "skip")[0])
        return rows

    def test_every_fact_that_can_be_asked_is_asked_once_and_no_other(self):
        with no_decoys():
            rows = self.everything(self.anna)
        self.assertEqual(sorted(row.fact_id for row in rows), sorted(ASKABLE))
        # not: h3 a plant the release could not match, h4 "not a host", h5 only in a database, h6 no web address,
        # s4 a genus with no other genus to stand beside it, o1 to o3 a species of a genus that is not open
        self.assertEqual({row.subject for row in rows}, {"species:T-1", "species:T-2", "species:T-3"})
        with no_decoys():
            self.assertIsNone(fact_game.next_question(self.anna))

    def test_a_question_shows_our_name_beside_two_that_no_source_gives_for_that_species(self):
        with no_decoys():
            rows = self.everything(self.anna)
        for row in rows:
            with self.subTest(fact=row.fact_id):
                about = KnowledgeFact.objects.get(pk=row.fact_id)
                labels = [option["label"] for option in row.shown["options"]]
                self.assertEqual((len(labels), len(set(labels)), row.shown["ours"], row.decoy), (3, 3, about.label, False))
                recorded = set(KnowledgeFact.objects.filter(subject=row.subject).values_list("label", flat=True))
                self.assertEqual(recorded.intersection(labels), {about.label})
                self.assertEqual(row.predicate, about.predicate)
        by_fact = {row.fact_id: row for row in rows}
        # the same kind of thing: countries beside a country, sizes beside a size, species beside a species
        self.assertEqual({option["target"].partition(":")[0] for option in by_fact["p1"].shown["options"]}, {"country"})
        self.assertTrue(all(option["label"].endswith(" mm") for option in by_fact["z1"].shown["options"]))
        self.assertNotIn("Pinus L.", [option["label"] for row in rows for option in row.shown["options"]])
        # and names that are hard to rule out without reading come first: the other countries of the same continent
        self.assertEqual({option["label"] for option in by_fact["p1"].shown["options"]}, {"Mexico", "United States", "Canada"})

    def test_only_sources_a_person_can_open(self):
        with no_decoys():
            rows = self.everything(self.anna)
        for row in rows:
            self.assertIn(row.source_id, (WOOD, SCHEDL))
            self.assertRegex(row.shown["link"], r"^https://")
            self.assertTrue(row.shown["citation"])
        by_fact = {row.fact_id: row for row in rows}
        self.assertEqual((by_fact["p1"].shown["where"], by_fact["p1"].source_id), ("p. 3", WOOD))
        # h1 has two sources; the one that says where to look is the one shown
        self.assertEqual((by_fact["h1"].shown["where"], by_fact["h1"].source_id), ("p. 12", WOOD))

    def test_a_decoy_looks_like_any_question_and_has_no_name_of_ours(self):
        with only_decoys():
            rows = [fact_game.answer(self.anna, fact_game.next_question(self.anna).pk, "skip")[0] for _ in range(12)]
        for row in rows:
            labels = [option["label"] for option in row.shown["options"]]
            self.assertEqual((row.decoy, row.fact_id, row.shown["ours"], len(set(labels)), row.sure), (True, "", "", 3, True))
            recorded = set(KnowledgeFact.objects.filter(subject=row.subject).values_list("label", flat=True))
            self.assertFalse(recorded.intersection(labels))
            self.assertIn(row.source_id, (WOOD, SCHEDL))   # a real source of that species' facts of that kind
            self.assertTrue(KnowledgeFact.objects.filter(subject=row.subject, section=row.section, evidence__source=row.source_id).exists())
        self.assertEqual(len({row.question for row in rows}), 12)

    def test_how_often_a_decoy_comes(self):
        for judged, draw, decoy in ((0, 0.29, True), (0, 0.31, False), (10, 0.14, True), (10, 0.16, False)):
            with self.subTest(judged=judged, draw=draw):
                FactGameAnswer.objects.all().delete()
                for n in range(judged):
                    self.ask(self.anna, "absent", decoy=True, wrong=[f"Plantus numero{n} L.", f"Plantus alter{n} L.", f"Plantus tertius{n} L."])
                with mock.patch.object(fact_game.random, "random", return_value=draw):
                    self.assertEqual(fact_game.next_question(self.anna).decoy, decoy)

    def test_a_new_reader_gets_a_fact_we_are_sure_of_at_least_every_third_time(self):
        sure = []
        with no_decoys(), mock.patch.object(fact_game, "TRIES", 40):   # two sure facts among nineteen: it has to look around
            for _ in range(4):
                row = fact_game.next_question(self.anna)
                sure.append(row.sure)
                self.assertEqual(row.sure, row.fact_id in ("h1", "z1"))
                fact_game.answer(self.anna, row.pk, "skip")
        self.assertTrue(sure[0])
        self.assertTrue(sure[3] or sure[1] or sure[2])

    def test_what_another_reader_answered_and_is_not_settled_comes_first(self):
        self.ask(self.anna, PINE)                                   # anna had her sure one
        self.ask(self.ben, "absent", fact_id="t2", source=SCHEDL, subject="species:T-3", wrong=(PINE, SPRUCE))
        with no_decoys():
            row = fact_game.next_question(self.anna)
        self.assertEqual((row.fact_id, row.source_id), ("t2", SCHEDL))   # with more readers it can settle
        with no_decoys():
            self.assertNotEqual(fact_game.next_question(self.ben).fact_id, "t2")   # never one's own again

    def test_a_reader_can_choose_what_to_read_about(self):
        with no_decoys():
            self.assertEqual({row.section for row in self.everything(self.anna, "size")}, {"size"})
            self.assertEqual({row.section for row in self.everything(self.ben, "nonsense")}, {"hosts", "places", "size"})
        self.assertEqual([value for value, _ in fact_game.FOCUS], ["hosts", "places", "fungi", "organisms", "size"])

    def test_the_question_handed_out_stays_until_it_is_answered(self):
        with no_decoys():
            first = fact_game.next_question(self.anna)
            again = fact_game.next_question(self.anna)
            self.assertEqual((again.pk, again.shown), (first.pk, first.shown))   # the same names in the same order
            other = fact_game.next_question(self.anna, "size" if first.section != "size" else "places")
            self.assertNotEqual(other.pk, first.pk)
            self.assertEqual(fact_game.next_question(self.anna).pk, first.pk)    # and it is still waiting
        self.assertEqual(FactGameAnswer.objects.filter(player=self.anna, choice="").count(), 2)

    def test_a_source_that_did_not_open_is_not_offered_again(self):
        row = self.hand(self.anna, fact_id="p1")
        self.say(row, "no_access")
        with no_decoys():
            rows = self.everything(self.anna)
        self.assertEqual({one.source_id for one in rows}, {SCHEDL})
        self.assertEqual({one.fact_id for one in rows}, {"h2", "s3", "t1", "t2", "t3"})   # h1 has Schedl too, but no page there... and Wood

    def test_species_of_a_group_that_is_not_open_are_never_asked_about(self):
        KnowledgeOpenGroup.objects.all().delete()
        waiting = self.hand(self.anna)
        self.assertFalse(fact_game.available())
        self.assertIsNone(fact_game.next_question(self.anna))
        KnowledgeOpenGroup.objects.create(subject="genus:Otherus")
        with no_decoys():
            rows = self.everything(self.anna)
        self.assertEqual({row.subject for row in rows}, {"species:O-1"})
        self.assertFalse(FactGameAnswer.objects.filter(pk=waiting.pk).exists())   # a question about a group closed since is dropped

    def test_the_next_question_takes_a_handful_of_queries(self):
        self.ask(self.anna, PINE)
        with no_decoys(), mock.patch.object(fact_game._Index, "somewhere", return_value=("species:T-1", "places")):
            fact_game.next_question(self.ben)   # the list of open species is kept after the first time
            FactGameAnswer.objects.filter(player=self.ben).delete()
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(fact_game.next_question(self.anna).fact_id, "p1")
        # open groups, what she was asked, others' open answers, the species, its facts and their updates, the sources,
        # the names the same source gives; then the row (inside a savepoint here)
        self.assertLessEqual(len(queries), 11, [query["sql"][:90] for query in queries])

    def test_knowing_that_there_is_nothing_costs_one_query(self):
        KnowledgeOpenGroup.objects.all().delete()
        with self.assertNumQueries(1):
            self.assertFalse(fact_game.available())


class NothingLoadedTests(PageBehaviourCase):
    """Production today: no release, no open group. The game is not there, and nothing else changes."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def test_the_page_says_so_and_asks_nothing(self):
        page = self.client.get(reverse("fact_game"))
        self.assertContains(page, "There is nothing to read yet")
        self.assertNotContains(page, "fact_game.js")
        self.assertNotContains(page, "Your reading")
        answer = self.client.post(reverse("fact_game_next")).json()
        self.assertIn("fg-nothing-left", answer["card"])
        self.assertFalse(FactGameAnswer.objects.exists())

    def test_the_game_home_and_how_to_play_do_not_mention_it(self):
        for name in ("game_home", "game_how"):
            with self.subTest(page=name):
                self.assertNotContains(self.client.get(reverse(name)), "Check the Source")


class PageTests(ReadingCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.anna)

    def next(self, **data):
        return self.client.post(reverse("fact_game_next"), data).json()["card"]

    def send(self, pick, row=None, **data):
        row = row or FactGameAnswer.objects.filter(player=self.anna, choice="").latest("pk")
        return self.client.post(reverse("fact_game_answer"), {"id": row.pk, "pick": pick, **data})

    def test_signed_in_only_and_changes_only_by_post(self):
        self.client.logout()
        for name in PAGES:
            with self.subTest(page=name):
                for answer in (self.client.get(reverse(name)), self.client.post(reverse(name))):
                    self.assertRedirects(answer, f"{reverse('login')}?next={reverse(name)}", fetch_redirect_response=False)
        self.client.force_login(self.anna)
        for name in PAGES[1:]:
            self.assertEqual(self.client.get(reverse(name)).status_code, 405)
        self.assertFalse(FactGameAnswer.objects.exists())

    def test_the_page(self):
        page = self.client.get(reverse("fact_game"))
        self.assertContains(page, '<h1 class="page-title">Check the Source</h1>', html=True)
        for part in ("css/fact_game.css", "js/fact_game.js", 'id="fg-card"', "Read about", "Host plants", "Distribution", "Size"):
            self.assertContains(page, part)
        self.assertNotContains(page, "Your reading")   # nothing answered yet
        self.assertFalse(FactGameAnswer.objects.exists())   # looking at the page hands out nothing

    def test_the_game_home_and_how_to_play_show_it_when_there_are_questions(self):
        self.assertContains(self.client.get(reverse("game_home")), 'data-testid="source-game-tile"')
        how = self.client.get(reverse("game_how"))
        for part in ('id="source"', 'href="#source"', '<option value="source">', "not part of your score yet"):
            self.assertContains(how, part)
        KnowledgeOpenGroup.objects.all().delete()
        self.assertNotContains(self.client.get(reverse("game_home")), "source-game-tile")
        self.assertNotContains(self.client.get(reverse("game_how")), 'id="source"')

    def test_a_question_does_not_give_itself_away(self):
        """A real question and a decoy are the same page but for the names; nothing marks the name we have."""
        cards = []
        for draw in (0.99, 0.0):
            FactGameAnswer.objects.all().delete()
            with mock.patch.object(fact_game.random, "random", return_value=draw):
                answer = self.client.post(reverse("fact_game_next")).json()
            self.assertEqual(list(answer), ["card"])
            row = FactGameAnswer.objects.get()
            card = answer["card"]
            for option in row.shown["options"]:
                self.assertIn(option["text"], card)
            self.assertIn(row.shown["link"], card)
            self.assertIn('target="_blank" rel="noopener noreferrer"', card)
            for secret in ("decoy", "ours", row.source_id, row.question):
                self.assertNotIn(secret, card)
            if row.fact_id:
                self.assertNotIn(f'"{row.fact_id}"', card)
            shape = re.sub(r'name="csrfmiddlewaretoken" value="[^"]*"', "", card)
            cards.append(re.findall(r"<(?:input|button|label|form)[^>]*>", shape.replace(f'value="{row.pk}"', "")))
        self.assertEqual(cards[0], cards[1])
        self.assertEqual(sum('type="radio"' in tag for tag in cards[0]), 4)
        self.assertFalse(FactGameAnswer.objects.get().decoy is False)   # (the second one was the decoy)

    def test_an_answer_gets_its_result_once(self):
        row = self.hand(self.anna)
        first = self.send("0", row)
        card = first.json()["card"]
        for part in ("That matches what we have.", "+80 points", "We are fairly sure of this fact.", "Your answer", "What we have",
                     "No other reader has answered this one yet.", reverse("species_page", args=["T-1"]) + "#kg-hosts", "Flag this fact"):
            self.assertIn(part, card)
        self.assertIn("Source points", first.json()["reading"])
        again = self.send("absent", row).json()   # a second answer changes nothing and shows the first result
        self.assertIn("That matches what we have.", again["card"])
        self.assertEqual(scored(row), (True, 0.8, 80))
        self.assertEqual((FactGameAnswer.objects.get().choice, FactGameReader.objects.get().points), ("same", 80))

    def test_what_the_result_says(self):
        for pick, fact_id, source, said in (
                ("absent", "h1", WOOD, ("We have <i>Pinus radiata</i> for this source.", "−140 points", "We are fairly sure")),
                ("1", "h2", SCHEDL, ("We have <i>Picea abies</i> for this source.", "−47 points", "We are not sure of this fact yet, so it counts for little until it is settled.")),
                ("0", "h2", SCHEDL, ("That matches what we have.", "+60 points", "We are not sure of this fact yet"))):
            with self.subTest(pick=pick, fact=fact_id):
                FactGameAnswer.objects.all().delete()
                card = self.send(pick, self.hand(self.anna, fact_id=fact_id, source=source)).json()["card"]
                for part in said:
                    self.assertIn(part, card)

    def test_what_the_result_of_a_decoy_says(self):
        for pick, said in (("absent", ("Right: we have none of these for this source.", "+90 points", "We are fairly sure of this.")),
                           ("0", ("We have none of these for this source.", "−187 points", "you can add the fact on the species page"))):
            with self.subTest(pick=pick):
                FactGameAnswer.objects.all().delete()
                card = self.send(pick, self.hand(self.anna, decoy=True, wrong=(ALBA, FAGUS, BETULA))).json()["card"]
                for part in said:
                    self.assertIn(part, card)
                self.assertNotIn("Flag this fact", card)   # there is no fact

    def test_what_other_readers_chose_is_shown_as_numbers_only(self):
        self.ask(self.ben, PINE)
        self.ask(self.carla, "absent")
        self.ask(self.dana, BETULA, wrong=(BETULA, FAGUS))   # dana saw another name beside it
        card = self.send("0", self.hand(self.anna)).json()["card"]
        self.assertIn("what 3 other readers chose", card)
        self.assertEqual(re.findall(r'<span class="fg-count">(\d+)</span>', card), ["1", "0", "0", "1", "1"])   # ours, two others, not there, another name
        for name in ("ben", "carla", "dana"):
            self.assertNotIn(name, card)

    def test_skipping_and_a_source_that_does_not_open_cost_nothing_and_go_on(self):
        for pick in ("skip", "no_access"):
            with self.subTest(pick=pick), mock.patch.object(fact_game.random, "random", return_value=0.99):
                self.next()
                row = FactGameAnswer.objects.filter(player=self.anna, choice="").get()
                answer = self.send(pick, row).json()
                self.assertIn('data-testid="fg-question"', answer["card"])   # straight on to another question
                self.assertNotIn(f'name="id" value="{row.pk}"', answer["card"])
                row.refresh_from_db()
                self.assertEqual((row.choice, row.right, row.points), (pick, None, 0))
        self.assertFalse(FactGameReader.objects.exists())
        self.assertIn("not judged", self.client.get(reverse("fact_game")).content.decode())

    def test_what_is_refused(self):
        row = self.hand(self.anna)
        for pick in ("", "9", "same", "-1"):
            with self.subTest(pick=pick):
                self.assertEqual(self.send(pick, row).status_code, 400)
        theirs = self.hand(self.ben)
        for sent in ({"id": theirs.pk, "pick": "0"}, {"id": "nothing", "pick": "0"}, {"pick": "0"}, {"id": 10 ** 20, "pick": "0"}):
            with self.subTest(sent=sent):   # not hers, or not there: she gets her own question again, and nothing is answered
                answer = self.client.post(reverse("fact_game_answer"), sent)
                self.assertIn("That question was updated in the meantime", answer.json()["card"])
        self.assertFalse(FactGameAnswer.objects.exclude(choice="").exists())

    def test_the_time_it_took_is_kept_within_reason(self):
        for sent, kept in (("42", 42), ("999999", 3600), ("-5", None), ("soon", None)):
            FactGameAnswer.objects.all().delete()
            self.send("0", self.hand(self.anna), seconds=sent)
            self.assertEqual(FactGameAnswer.objects.get().seconds, kept)

    def test_your_reading(self):
        self.send("0", self.hand(self.anna))
        self.send("skip", self.hand(self.anna, fact_id="h2", source=SCHEDL))
        self.update("remove", "h1", note="Not in the paper")
        page = self.client.get(reverse("fact_game")).content.decode()
        for part in ("Your reading", "<dd>2</dd>", "<dd>0 of 1</dd>", "<dd>−233</dd>", "Not a proven reader yet", "you have 1",
                     "<strong>−233</strong> settled", "first +80: the fact was updated", "not judged", "Skipped"):
            self.assertIn(part, page)


class FlagTests(ReadingCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.anna)

    def flag(self, row, **data):
        return self.client.post(reverse("fact_game_flag"), {"id": row.pk, **data})

    def test_a_flag_is_a_question_this_vote_on_the_facts_page_with_its_reason(self):
        row = self.ask(self.anna, "absent")
        answer = self.flag(row, reason="not_in_source", text="Table 2 lists other trees")
        self.assertContains(answer, "Your flag shows beside the fact")
        vote = KnowledgeVote.objects.get()
        self.assertEqual((vote.fact_id, vote.user, vote.agrees, vote.reason), ("h1", self.anna, False, "not_in_source"))
        self.assertEqual(KnowledgeComment.objects.get().text, "Table 2 lists other trees")
        self.assertContains(self.client.get(reverse("fact_card", args=["h1"])), "Table 2 lists other trees")   # beside the fact

    def test_not_in_the_source_is_ready_to_send_after_does_not_say(self):
        said_no = self.client.post(reverse("fact_game_answer"), {"id": self.hand(self.anna).pk, "pick": "absent"}).json()["card"]
        self.assertIn('<details class="fg-flag" open', said_no)
        self.assertIn('value="not_in_source" checked', said_no)
        FactGameAnswer.objects.all().delete()
        agreed = self.client.post(reverse("fact_game_answer"), {"id": self.hand(self.anna).pk, "pick": "0"}).json()["card"]
        self.assertIn("Flag this fact", agreed)
        self.assertNotIn("checked", agreed)
        self.assertNotIn('<details class="fg-flag" open', agreed)

    def test_what_is_refused(self):
        waiting, decoy = self.hand(self.anna), self.ask(self.anna, "absent", decoy=True, wrong=(ALBA, FAGUS, BETULA))
        skipped, theirs = self.ask(self.anna, "skip", fact_id="h2", source=SCHEDL), self.ask(self.ben, "absent", fact_id="p1", wrong=("Germany", "France"))
        for row, data, why in (
                (waiting, {"reason": "not_in_source"}, "answer the question first"),   # it would tell a real question from a decoy
                (skipped, {"reason": "not_in_source"}, "answer the question first"),
                (theirs, {"reason": "not_in_source"}, "answer the question first"),
                (decoy, {"reason": "not_in_source"}, "no fact to flag"),
                (self.say(waiting, PINE), {}, "say why"),
                (waiting, {"reason": "because"}, "say why"),
                (waiting, {"reason": "other"}, "explain it"),
        ):
            with self.subTest(row=row.pk, data=data):
                self.assertContains(self.flag(row, **data), why, status_code=400)
        self.assertEqual(self.client.post(reverse("fact_game_flag"), {"reason": "doubtful"}).status_code, 400)
        self.assertFalse(KnowledgeVote.objects.exists())

    def test_a_fact_of_a_group_that_was_closed_since_cannot_be_flagged(self):
        row = self.ask(self.anna, "absent")
        KnowledgeOpenGroup.objects.all().delete()
        self.assertContains(self.flag(row, reason="doubtful"), "not open", status_code=400)

    def test_a_flag_counts_for_other_readers_not_for_the_one_who_flagged(self):
        mine, theirs = (self.ask(player, what, fact_id="h2", source=SCHEDL) for player, what in ((self.anna, "absent"), (self.ben, SPRUCE)))
        self.assertEqual([scored(mine), scored(theirs)], [(False, 0.6, -46.67), (True, 0.6, 60)])
        self.flag(mine, reason="not_in_source")
        self.assertEqual([scored(mine), scored(theirs)], [(False, 0.6, -46.67), (True, 0.48, 48)])   # 1.2 / 2.5
        card = self.client.post(reverse("fact_game_answer"), {"id": mine.pk, "pick": "absent"}).json()["card"]
        self.assertIn("You have flagged this fact", card)


class CacheTests(ReadingCase):
    def test_the_list_of_open_species_is_kept_and_follows_the_open_groups(self):
        self.assertTrue(fact_game.available())
        with self.assertNumQueries(1):   # only which groups are open
            self.assertTrue(fact_game.available())
        KnowledgeOpenGroup.objects.create(subject="genus:Otherus")
        self.assertIn("species:O-1", fact_game._Index().sections["hosts"])
        cache.clear()
        self.assertTrue(fact_game.available())
        self.assertIsNotNone(scores)
