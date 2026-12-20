"""
Fact Check: which statements are handed out, the page, and what it posts (fact_game.py, fact_game_views.py).
Signed-in players only; nothing anywhere until a release is loaded and a group is opened; a statement never gives away
whether it is a fact of ours or a check; one answer per statement; a denial goes to the fact's page, or is kept back.
Judging is in test_fact_game.py.
"""
import re
from unittest import mock

from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from beetlesgallery.beetles_app import fact_game, game_levels
from beetlesgallery.beetles_app.models import FactGameAnswer, FactGameReader, KnowledgeComment, KnowledgeFact, KnowledgeOpenGroup, KnowledgeVote
from beetlesgallery.beetles_app.test_fact_game import ALBA, COST, SCHEDL, WOOD, WORK, ReadingCase, scored
from beetlesgallery.beetles_app.testing import PageBehaviourCase

# The facts a person can be asked to read. Not: h3 a plant the release could not match, h4 "not a host", h5 only in a
# database, h6 no web address, o1 to o3 a species of a genus that is not open
ASKABLE = {"h1", "h2", "p1", "z1", "s1", "s2", "s3", "s4", "q1", "q2", "q3", "y1", "y2", "t1", "t2", "t3", "r1", "r2", "x1", "x2"}
PAGES = ("fact_game", "fact_game_next", "fact_game_answer", "fact_game_flag")
REAL, MADE, KNOWN = 0.99, 0.0, 0.45   # what random.random() gives, for a new reader (60% checks): no check; made-up; known


def draws(value):
    """Hand out this kind of statement, and look around long enough to find one (the release here is tiny)."""
    return mock.patch.multiple(fact_game, TRIES=80, random=mock.Mock(wraps=fact_game.random, random=mock.Mock(return_value=value)))


class PickingTests(ReadingCase):
    def _answer_pick(self, row):
        if row.shown.get("style") == "mcq":
            cand = row.shown.get("candidate_index")
            return f"opt:{cand}" if cand is not None else "none"
        return "yes" if row.kind != "made" else "no"

    def everything(self, player, focus="", stop_at_revisited=False):
        """Ask until nothing is left: every statement this player can get."""
        rows = []
        for _ in range(60):
            row = fact_game.next_question(player, focus)
            if row is None or (stop_at_revisited and row.shown.get("revisited")):
                break
            rows.append(fact_game.answer(player, row.pk, self._answer_pick(row))[0])
        return rows

    def test_every_fact_that_can_be_read_is_handed_out_once_and_no_other(self):
        with draws(REAL):
            rows = self.everything(self.anna)
            self.assertIsNone(fact_game.next_question(self.anna))
        self.assertEqual(sorted(row.fact_id for row in rows), sorted(ASKABLE))
        self.assertEqual({row.subject for row in rows}, {"species:T-1", "species:T-2", "species:T-3"})
        for row in rows:
            about = KnowledgeFact.objects.get(pk=row.fact_id)
            self.assertEqual((row.kind, row.shown["statement"]["label"], row.predicate, row.round, row.source_shown),
                             ("real", about.label, about.predicate, 1, True))

    def test_only_sources_a_person_can_open(self):
        with draws(REAL):
            rows = self.everything(self.anna)
        for row in rows:
            self.assertIn(row.source_id, (WOOD, SCHEDL))
            self.assertRegex(row.shown["link"], r"^https://")
            self.assertTrue(row.shown["citation"])
        by_fact = {row.fact_id: row for row in rows}
        self.assertEqual((by_fact["p1"].shown["where"], by_fact["p1"].source_id), ("p. 3", WOOD))
        # h1 has two sources; the one that says where to look is the one shown
        self.assertEqual((by_fact["h1"].shown["where"], by_fact["h1"].source_id), ("p. 12", WOOD))

    def test_a_made_up_statement_is_something_no_source_says_about_that_species(self):
        with draws(MADE):
            rows = []
            for _ in range(12):
                row = fact_game.next_question(self.anna)
                self.assertIsNotNone(row)
                rows.append(fact_game.answer(self.anna, row.pk, "none" if row.shown.get("style") == "mcq" else "no")[0])
        for row in rows:
            self.assertEqual((row.kind, row.fact_id), ("made", ""))
            self.assertIn(row.source_id, (WOOD, SCHEDL))   # a real source of that species' facts of that kind
            self.assertTrue(KnowledgeFact.objects.filter(subject=row.subject, section=row.section, evidence__source=row.source_id).exists())
            options = row.shown.get("options") or [row.shown["statement"]]
            for opt in options:
                opt_subject = opt.get("subject") or row.subject
                opt_section = opt.get("section") or row.section
                self.assertFalse(KnowledgeFact.objects.filter(subject=opt_subject, section=opt_section, label=opt["label"]).exists())
                if opt_section == "places":
                    self.assertTrue(opt["target"].startswith(("country:", "subdivision:")))
                elif opt_section == "size":
                    self.assertTrue(opt["label"].endswith(" mm"))
        self.assertEqual(len({row.question for row in rows}), 12)

    def test_a_fact_we_know_is_one_the_release_is_sure_of_while_nothing_is_settled(self):
        with draws(KNOWN):
            rows = []
            for _ in range(3):
                row = fact_game.next_question(self.anna)
                rows.append(fact_game.answer(self.anna, row.pk, self._answer_pick(row))[0])
        self.assertEqual(sorted((row.kind, row.fact_id) for row in rows[:2]), [("sure", "h1"), ("sure", "z1")])   # the two of level high
        self.assertEqual(rows[2].kind, "real")   # no more of them: then a fact to read, a check alone is no game

    def test_a_fact_we_know_is_a_settled_one_when_there_is_one(self):
        self.settle()   # an editor confirms h2 in Schedl
        with draws(KNOWN):
            row = fact_game.next_question(self.anna)
        self.assertEqual((row.kind, row.fact_id, row.source_id), ("settled", "h2", SCHEDL))
        with draws(REAL):
            self.assertNotIn("h2", [one.fact_id for one in self.everything(self.ben)])   # never handed out as an open one

    @mock.patch.object(fact_game.scores, "trust", return_value=(2, 0.9))
    def test_what_proven_readers_agree_on_is_settled_too(self, _):
        readers = [self.ben, self.carla, self.dana, self.editor]   # for each of them, three others
        self.prove(*readers)
        for reader in readers:
            self.ask(reader, "yes", fact_id="t2", source=SCHEDL)
        with draws(KNOWN):
            row = fact_game.next_question(self.anna)
        self.assertEqual((row.kind, row.fact_id), ("settled", "t2"))
        for reader in readers:
            self.ask(reader, "absent", fact_id="t3", source=SCHEDL)
        with draws(REAL):   # and what they agree is not there is not handed out again
            self.assertNotIn("t3", [one.fact_id for one in self.everything(self.anna)])

    def test_how_often_a_check_comes(self):
        def kind_at(draw):
            FactGameAnswer.objects.filter(player=self.anna, choice="").delete()
            with draws(draw):
                return fact_game.next_question(self.anna).kind
        self.assertEqual([kind_at(draw) for draw in (0.29, 0.31, 0.59, 0.61)], ["made", "sure", "sure", "real"])   # calibrating reader: 60%
        for _ in range(10):
            self.check(self.anna)
        self.assertEqual([kind_at(draw) for draw in (0.04, 0.06, 0.09, 0.11)], ["made", "sure", "sure", "real"])   # proven reader: 10% (90% open work)
        for _ in range(5):
            self.check(self.anna, False)
        self.assertEqual([kind_at(draw) for draw in (0.29, 0.31, 0.59, 0.61)], ["made", "sure", "sure", "real"])   # checks going badly: recalibrate at 60%

    def test_what_another_reader_answered_and_is_not_settled_comes_first(self):
        self.ask(self.ben, "absent", fact_id="t2", source=SCHEDL)
        with draws(REAL):
            row = fact_game.next_question(self.anna)
            self.assertEqual((row.fact_id, row.source_id, row.kind), ("t2", SCHEDL, "real"))   # with more readers it can settle
            self.assertNotEqual(fact_game.next_question(self.ben).fact_id, "t2")              # never one's own again

    def test_a_reader_can_choose_what_to_read_about(self):
        with draws(REAL):
            self.assertEqual({row.section for row in self.everything(self.anna, "size")}, {"size"})
            self.assertEqual({row.section for row in self.everything(self.ben, "nonsense")}, {"hosts", "places", "size"})
        self.assertEqual([value for value, _ in fact_game.FOCUS], ["hosts", "places", "fungi", "organisms", "size"])

    def test_the_statement_handed_out_stays_until_it_is_answered(self):
        with draws(REAL):
            first = fact_game.next_question(self.anna)
            again = fact_game.next_question(self.anna)
            self.assertEqual((again.pk, again.shown), (first.pk, first.shown))
            other = fact_game.next_question(self.anna, "size" if first.section != "size" else "places")
            self.assertNotEqual(other.pk, first.pk)
            self.assertEqual(fact_game.next_question(self.anna).pk, first.pk)    # and it is still waiting
        self.assertEqual(FactGameAnswer.objects.filter(player=self.anna, choice="").count(), 2)

    def test_a_source_that_did_not_open_is_not_offered_again(self):
        self.say(self.hand(self.anna, fact_id="p1"), "no_access")
        with draws(REAL):
            # Pass 1 serves only SCHEDL while any SCHEDL facts remain unseen
            rows = self.everything(self.anna, stop_at_revisited=True)
        self.assertEqual({one.source_id for one in rows}, {SCHEDL})
        self.assertEqual({one.fact_id for one in rows}, {"h1", "h2", "s3", "t1", "t2", "t3"})   # the facts Schedl has too
        # Once SCHEDL is completely exhausted, Pass 2 falls back to WOOD with revisited=True
        revisited = FactGameAnswer.objects.filter(player=self.anna, choice="").get()
        self.assertEqual(revisited.source_id, WOOD)
        self.assertTrue(revisited.shown.get("revisited"))

    def test_species_of_a_group_that_is_not_open_are_never_asked_about(self):
        # With open groups explicitly configured, only species inside those open groups are eligible
        waiting = self.hand(self.anna)
        KnowledgeOpenGroup.objects.all().delete()
        KnowledgeOpenGroup.objects.create(subject="genus:Otherus")
        with draws(REAL):
            rows = self.everything(self.anna)
        self.assertEqual({row.subject for row in rows}, {"species:O-1"})
        self.assertFalse(FactGameAnswer.objects.filter(pk=waiting.pk).exists())   # one about a group closed since is dropped

        # When no open groups are configured at all, loaded readable KG facts still make Fact Check available
        KnowledgeOpenGroup.objects.all().delete()
        cache.clear()
        self.assertTrue(fact_game.available())
        self.assertIsNotNone(fact_game.next_question(self.anna))

        # When zero readable KG facts exist, Fact Check is unavailable
        KnowledgeFact.objects.all().delete()
        cache.clear()
        self.assertFalse(fact_game.available())
        self.assertIsNone(fact_game.next_question(self.anna))

    def test_the_next_statement_takes_a_handful_of_queries(self):
        self.ask(self.ben, "yes")
        for draw, most in ((REAL, 28), (MADE, 28), (KNOWN, 28)):
            with self.subTest(draw=draw), draws(draw), mock.patch.object(fact_game._Index, "somewhere", return_value=("species:T-1", "hosts")):
                fact_game.next_question(self.carla)   # the list of open species is kept after the first time
                FactGameAnswer.objects.filter(player__in=[self.carla, self.anna], choice="").delete()
                with CaptureQueriesContext(connection) as queries:
                    self.assertIsNotNone(fact_game.next_question(self.anna))
                self.assertLessEqual(len(queries), most, [query["sql"][:90] for query in queries])

    def test_knowing_that_there_is_nothing_costs_one_query(self):
        KnowledgeOpenGroup.objects.all().delete()
        KnowledgeFact.objects.all().delete()
        cache.clear()
        with self.assertNumQueries(2):
            self.assertFalse(fact_game.available())

    def test_the_list_of_open_species_is_kept_and_follows_the_open_groups(self):
        self.assertTrue(fact_game.available())
        with self.assertNumQueries(0):   # versioned cache hit, invalidated when open groups or facts change
            self.assertTrue(fact_game.available())
        KnowledgeOpenGroup.objects.create(subject="genus:Otherus")
        self.assertIn("species:O-1", fact_game._Index().sections["hosts"])
        cache.clear()
        self.assertTrue(fact_game.available())

    def test_open_groups_for_picker_caches_and_invalidates_when_open_groups_change(self):
        cache.clear()
        first = fact_game.open_groups_for_picker()
        self.assertEqual(first, [("genus:Testus", "Testus (genus)")])
        # Mutating the returned list must not corrupt the cached value
        first.append(("genus:Fake", "Fake (genus)"))
        with self.assertNumQueries(1):   # only the open-group pk lookup for cache key
            second = fact_game.open_groups_for_picker()
        self.assertEqual(second, [("genus:Testus", "Testus (genus)")])
        # Adding a new open group immediately invalidates the cache key
        KnowledgeOpenGroup.objects.create(subject="genus:Otherus")
        third = fact_game.open_groups_for_picker()
        self.assertEqual(third, [("genus:Otherus", "Otherus (genus)"), ("genus:Testus", "Testus (genus)")])
        # Deleting all open groups returns an empty list
        KnowledgeOpenGroup.objects.all().delete()
        self.assertEqual(fact_game.open_groups_for_picker(), [])

    def test_adjacency_index_caches_and_invalidates_on_edits(self):
        cache.clear()
        fact_game.scores._new_release()
        index = fact_game._Index()
        adj1 = fact_game._Adjacency(index)
        self.assertFalse(adj1.from_cache)
        self.assertIn("species:T-1", adj1.species_names)
        self.assertIn("species:T-2", adj1.genus_to_species.get("testus", ()))
        self.assertIn("species:T-1", adj1.higher_to_daughters.get("genus:testus", ()))
        self.assertTrue(adj1.target_groups)
        self.assertTrue(adj1.targets_by_section)

        # Second build hits per-worker local cache with zero DB queries
        with self.assertNumQueries(0):
            adj2 = fact_game._Adjacency(index)
        self.assertTrue(adj2.from_cache)
        self.assertTrue(adj2.from_local)
        self.assertEqual(adj2.species_names, adj1.species_names)

        # Subsequent next_question() calls reuse the cached adjacency without re-scanning Taxon or distinct KnowledgeFact targets
        with draws(REAL), mock.patch.object(fact_game._Index, "somewhere", return_value=("species:T-1", "hosts")):
            fact_game.next_question(self.carla)
            FactGameAnswer.objects.filter(player__in=[self.carla, self.anna], choice="").delete()
            with CaptureQueriesContext(connection) as queries:
                row = fact_game.next_question(self.anna)
            self.assertIsNotNone(row)
        sqls = [q["sql"].lower() for q in queries]
        self.assertFalse(any(re.search(r'from\s+"?taxon"?\b', s) for s in sqls), sqls)
        self.assertFalse(
            any(re.search(r'from\s+"?knowledge_fact"?\b', s) and "distinct" in s and "knowledge_evidence" not in s for s in sqls),
            sqls,
        )

        # Source-only confirmation (Kind.SOURCE) does NOT churn the adjacency cache
        self.settle("h2", "https://doi.org/10.1234/schedl")
        adj_settled = fact_game._Adjacency(index)
        self.assertTrue(adj_settled.from_cache)

        # Live ADD edit bumps FACTS_EDITED and invalidates the cached adjacency
        self.add("Fagus sylvatica L.", source="https://doi.org/10.1234/wood", subject="species:T-1")
        adj3 = fact_game._Adjacency(index)
        self.assertFalse(adj3.from_cache)

    def test_stale_legacy_pending_row_is_replaced_while_pending_recall_stays(self):
        # Legacy pre-MCQ pending reading row (lacks "options") must never be reused
        legacy = self.hand(self.anna, fact_id="h1", source=WOOD)
        self.assertFalse((legacy.shown or {}).get("options"))
        # Pending recall row (source_shown=False, lacks "options") must be preserved
        recall = FactGameAnswer.objects.create(
            player=self.ben,
            question="recall-q-1",
            round=2,
            source_shown=False,
            kind="settled",
            fact_id="h2",
            subject="species:T-1",
            section="hosts",
            predicate="has_host",
            source_id=SCHEDL,
            shown={"name": "Testus unus", "statement": {"label": "Picea abies (L.) H.Karst.", "text": "Picea abies"},
                   "citation": "Schedl (1975)", "where": "", "link": "https://example.org/schedl",
                   "source_kind": "paper", "aspect": "", "sex": ""},
        )
        with draws(REAL):
            fresh = fact_game.next_question(self.anna)
        self.assertIsNotNone(fresh)
        self.assertNotEqual(fresh.pk, legacy.pk)
        self.assertFalse(FactGameAnswer.objects.filter(pk=legacy.pk).exists())
        self.assertEqual(fresh.shown.get("style"), "mcq")
        self.assertTrue(fresh.shown.get("options"))

        kept = fact_game.next_question(self.ben)
        self.assertIsNotNone(kept)
        self.assertEqual(kept.pk, recall.pk)
        self.assertFalse(kept.source_shown)

        # HTTP GET /game/source/ also replaces any stale legacy pending row immediately with an MCQ card
        from beetlesgallery.beetles_app.models import GamePreference

        GamePreference.objects.update_or_create(player=self.anna, defaults={"kept_perks": ["fact_check"]})
        FactGameAnswer.objects.filter(player=self.anna).delete()
        legacy_http = self.hand(self.anna, fact_id="h1", source=WOOD)
        self.client.force_login(self.anna)
        page = self.client.get(reverse("fact_game"))
        self.assertFalse(FactGameAnswer.objects.filter(pk=legacy_http.pk).exists())
        self.assertContains(page, 'data-fg-style="mcq"')
        self.assertContains(page, 'data-testid="fg-skip"')
        self.assertNotContains(page, '<h2 class="fg-ask">')


class NothingLoadedTests(PageBehaviourCase):
    """Production today: no release, no open group. The game is not there, and nothing else changes."""

    def setUp(self):
        super().setUp()
        from beetlesgallery.beetles_app.models import GamePreference

        GamePreference.objects.update_or_create(player=self.user, defaults={"kept_perks": ["fact_check"]})
        self.client.force_login(self.user)

    def test_the_page_says_so_and_asks_nothing(self):
        page = self.client.get(reverse("fact_game"))
        self.assertContains(page, "There is nothing to read yet")
        self.assertNotContains(page, 'id="fg-card"')
        self.assertContains(page, "fact_game.js")
        self.assertNotContains(page, "Your reading")
        answer = self.client.post(reverse("fact_game_next")).json()
        self.assertIn("fg-nothing-left", answer["card"])
        self.assertFalse(FactGameAnswer.objects.exists())

    def test_the_game_home_and_how_to_play_do_not_mention_it(self):
        for name in ("game_home", "game_how"):
            with self.subTest(page=name):
                resp = self.client.get(reverse(name))
                self.assertNotContains(resp, "Fact Check")
                self.assertNotContains(resp, "Check the Source")


class PageTests(ReadingCase):
    def setUp(self):
        super().setUp()
        from beetlesgallery.beetles_app.models import GamePreference

        GamePreference.objects.update_or_create(player=self.anna, defaults={"kept_perks": ["fact_check"]})
        self.client.force_login(self.anna)

    def send(self, pick, row=None, **data):
        row = row or FactGameAnswer.objects.filter(player=self.anna, choice="").latest("pk")
        return self.client.post(reverse("fact_game_answer"), {"id": row.pk, "pick": pick, **data})

    def card(self, pick, text="", **which):
        """The result card after this answer to a statement handed out for it."""
        return self.send(pick, self.hand(self.anna, **which), text=text).json()["card"]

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
        self.assertContains(page, '<h1 class="page-title">Fact Check</h1>', html=True)
        for part in (
            "css/fact_game.css", "js/fact_game.js", 'id="fg-card"', 'id="fg-toasts"',
            'data-testid="fg-header"', 'data-testid="fg-exit"', f'href="{reverse("game_home")}"',
            'data-testid="fg-level-bar"', 'data-testid="fg-goal-chip"', "0 today &middot; goal 20",
            'data-testid="fg-history-btn"', 'data-testid="progress-pop"',
            'data-testid="fg-mode-stats-section"',
            'data-fg-preloaded="1"', 'data-testid="fg-question"',
            'data-testid="fg-focus-btn"', 'data-testid="fg-focus-dialog"',
            'data-testid="fg-info-btn"', 'data-testid="fg-info-dialog"',
            "Read about", "Host plants", "Distribution", "Size",
        ):
            self.assertContains(page, part)
        # Full-viewport play shell suppresses site notice and section tab strips
        self.assertNotContains(page, 'data-testid="section-tabs-bar"')
        self.assertNotContains(page, 'data-testid="mobile-section-tabs"')
        self.assertNotContains(page, 'data-testid="fg-submode-bar"')   # single unified Fact Check game
        self.assertNotContains(page, 'class="fg-focus"')    # inline filter bar moved into Focus dialog
        self.assertNotContains(page, "&larr;")              # Exit pill replaces back link
        self.assertNotContains(page, "Your reading")        # nothing answered yet
        # First statement is preloaded directly on GET with zero extra round-trip, and reloading reuses it
        self.assertEqual(FactGameAnswer.objects.filter(player=self.anna, choice="").count(), 1)
        page_again = self.client.get(reverse("fact_game"))
        self.assertContains(page_again, 'data-fg-preloaded="1"')
        self.assertEqual(FactGameAnswer.objects.filter(player=self.anna, choice="").count(), 1)

    def test_the_game_play_toolbar_and_how_to_play_show_it_when_there_is_something_to_read(self):
        self.assertNotContains(self.client.get(reverse("game_home")), 'data-testid="source-game-tile"')
        self.assertContains(self.client.get(reverse("game_play", args=["mixed"])), 'data-testid="gmp-item-source"')
        how = self.client.get(reverse("game_how"))
        for part in ('id="source"', 'href="#source"', '<option value="source">', "Reading earns 45 points", "costs 45 points",
                     "80% of your latest 20 checks", "you get 15 more", "earns 12 points", "Source points count towards your overall score"):
            self.assertContains(how, part)
        KnowledgeOpenGroup.objects.all().delete()
        KnowledgeFact.objects.all().delete()
        cache.clear()
        self.assertNotContains(self.client.get(reverse("game_play", args=["mixed"])), 'data-testid="gmp-item-source"')
        self.assertNotContains(self.client.get(reverse("game_how")), 'id="source"')

    def test_a_statement_does_not_give_itself_away(self):
        """A fact of ours, one we made up and one we know are the same card shape with zero truth leakage."""
        self.settle()
        shapes, kinds = [], []
        for draw in (REAL, MADE, KNOWN):
            FactGameAnswer.objects.all().delete()
            with draws(draw):
                answer = self.client.post(reverse("fact_game_next"), {"focus": "hosts"}).json()
            self.assertEqual(list(answer), ["card"])
            row = FactGameAnswer.objects.get()
            card = answer["card"]
            kinds.append(row.kind)
            self.assertEqual(row.shown.get("style"), "mcq")
            for part in (row.shown["link"], 'target="_blank" rel="noopener noreferrer"',
                         "Which of these does the source state?",
                         "None of the above are in the source",
                         'data-testid="fg-skip"',
                         "flags the fact and source for editor review"):
                self.assertIn(part, card)
            # Minimalist card: no redundant species/fact-kind heading, Skip is a dedicated button beside Answer
            self.assertNotIn('<h2 class="fg-ask">', card)
            self.assertNotIn('data-testid="fg-no-access"', card)
            self.assertNotIn('data-testid="fg-opt-skip"', card)
            self.assertNotIn("&mdash;", card)
            for secret in (row.source_id, row.question, "candidate_index", "kind", "check", '"gen"'):
                self.assertNotIn(secret, card)
            if row.fact_id:
                self.assertNotIn(f'"{row.fact_id}"', card)
            card = re.sub(r'name="csrfmiddlewaretoken" value="[^"]*"', "", card).replace(f'value="{row.pk}"', "")
            shapes.append(re.findall(r"<(?:input|button|label|form|fieldset|div)\b[^>]*>", card))
        self.assertEqual(kinds, ["real", "made", "settled"])
        self.assertEqual(shapes[0], shapes[1])
        self.assertEqual(shapes[0], shapes[2])
        self.assertEqual(sum('type="radio"' in tag for tag in shapes[0]), 5)   # 4 facts + None of the above
        self.assertEqual(sum("<button " in tag for tag in shapes[0]), 3)       # Skip + Back + Submit

    def test_an_answer_gets_its_result_once(self):
        row = self.hand(self.anna, fact_id="h2", source=SCHEDL)
        first = self.send("yes", row)
        card = first.json()["card"]
        for part in ("Submitted for review", "This fact is not validated yet.", "+45 pts", "you get 15 more pts", "Your pick", "Host plant = <i>Picea abies",
                     "No other reader has answered this one yet.", "Flag this fact for review"):
            self.assertIn(part, card)
        self.assertNotIn("See the facts on the species page", card)
        self.assertNotIn('data-testid="fg-species"', card)
        self.assertNotIn("went to the curators", card)
        self.assertIn("Source points", first.json()["reading"])
        again = self.send("absent", row).json()   # a second answer changes nothing and shows the first result
        self.assertIn("Submitted for review", again["card"])
        self.assertIn("This fact is not validated yet.", again["card"])
        self.assertEqual(again["events"], [])
        self.assertEqual((FactGameAnswer.objects.get().choice, FactGameReader.objects.get().points), ("yes", WORK))
        self.assertFalse(KnowledgeVote.objects.exists())

    def test_a_denial_of_a_fact_of_ours_says_where_it_went(self):
        card = self.card("no", "Abies alba", fact_id="h2", source=SCHEDL)
        for part in ("Submitted for review", "This fact is not validated yet.", "+45 pts", "Your pick and your note went to the curators"):
            self.assertIn(part, card)
        self.assertNotIn("Flag this fact", card)   # it is flagged
        self.assertEqual((KnowledgeVote.objects.get().reason, KnowledgeComment.objects.get().text), ("other", "The source says: Abies alba"))
        self.assertIn("Your pick went to the curators", self.card("absent", fact_id="p1"))

    def test_what_the_result_of_a_check_says(self):
        self.settle()
        for pick, which, said in (
                ("no", {"kind": "made", "says": ALBA}, ("Correct", "This was a check: we made this statement up.", "+45 pts")),
                ("yes", {"kind": "made", "says": ALBA}, ("Not quite", "This was a check: we made this statement up.", "−45 pts", "View in Taxonomy browser")),
                ("yes", {"kind": "settled", "fact_id": "h2", "source": SCHEDL}, ("Correct", "This was a check: this fact is validated.", "+45 pts")),
                ("absent", {"kind": "settled", "fact_id": "h2", "source": SCHEDL},
                 ("Not quite", "This was a check: this fact was validated by a curator.", "−45 pts", "Still sure? Flag this fact for review",
                  'data-testid="fg-flag"', "data-flag-fact-open", 'data-flag-reason="not_in_source"')),
                ("yes", {"kind": "sure"}, ("Correct", "This was a check: we are fairly sure of this fact.", "+45 pts")),
                ("no", {"kind": "sure"}, ("Not quite", "This was a check: we are fairly sure the source says this", "it costs nothing", "0 pts", "Your pick went to the curators"))):
            with self.subTest(pick=pick, which=which):
                FactGameAnswer.objects.all().delete()
                card = self.card(pick, **which)
                for part in said:
                    self.assertIn(part, card)
                if which["kind"] == "made":
                    self.assertNotIn("Flag this fact", card)   # there is no fact
                    self.assertNotIn("curators", card)
        self.assertEqual([vote.fact_id for vote in KnowledgeVote.objects.all()], ["h1"])   # only the last: a settled fact is not flagged by itself

    def test_what_it_says_when_too_many_checks_were_wrong(self):
        for right in (True, False, False, False, False):
            self.check(self.anna, right)
        card = self.card("no", "Abies alba", fact_id="h2", source=SCHEDL)
        for part in (
            "Your pick is saved. You will receive points once it is reviewed or when other players agree with your choice.",
            "Your pick is saved and will be shared with curators once confirmed by review or other players.",
        ):
            self.assertIn(part, card)
        for part in ("0 pts", 'data-testid="fg-points"', "went to the curators", "Flag this fact", "you get 15 more"):
            self.assertNotIn(part, card)
        self.assertFalse(KnowledgeVote.objects.exists())
        page = self.client.get(reverse("fact_game")).content.decode()
        for part in ("1 of your latest 5 checks were correct", "your flags are not sent to the editors", "flag not sent",
                     '<dd><span class="digit-group">1</span> of <span class="digit-group">5</span></dd>'):
            self.assertIn(part, page)

    def test_what_other_readers_answered_is_shown_as_numbers_only(self):
        for player, what in ((self.ben, "yes"), (self.carla, "absent"), (self.dana, "yes")):
            self.ask(player, what, fact_id="h2", source=SCHEDL)
        card = self.send("no", self.hand(self.anna, fact_id="h2", source=SCHEDL)).json()["card"]
        self.assertIn("what 3 other readers answered", card)
        self.assertEqual(
            re.findall(r'<span class="fg-count">(\d+) readers?</span>', card),
            ["2", "0", "1"],
        )   # yes, something else, not mentioned
        for name in ("ben", "carla", "dana"):
            self.assertNotIn(name, card)

    def test_skipping_and_a_source_that_does_not_open_cost_nothing_and_go_on(self):
        for pick in ("skip", "no_access"):
            with self.subTest(pick=pick), draws(REAL):
                FactGameAnswer.objects.filter(player=self.anna).delete()
                self.client.post(reverse("fact_game_next"))
                row = FactGameAnswer.objects.filter(player=self.anna, choice="").get()
                answer = self.send(pick, row).json()
                self.assertIn('data-testid="fg-question"', answer["card"])   # straight on to another one
                self.assertNotIn(f'name="id" value="{row.pk}"', answer["card"])
                row.refresh_from_db()
                self.assertEqual((row.choice, row.right, row.points), (pick, None, 0))
                next_pending = FactGameAnswer.objects.filter(player=self.anna, choice="").get()
                self.assertNotEqual(next_pending.source_id, row.source_id)   # DB-persisted skip defers skipped source
        self.assertFalse(FactGameReader.objects.exists())
        self.assertIn("no points", self.client.get(reverse("fact_game")).content.decode())

    def test_what_is_refused(self):
        row = self.hand(self.anna)
        for pick in ("", "9", "same", "0"):
            with self.subTest(pick=pick):
                self.assertEqual(self.send(pick, row).status_code, 400)
        theirs = self.hand(self.ben)
        for sent in ({"id": theirs.pk, "pick": "yes"}, {"id": "nothing", "pick": "yes"}, {"pick": "yes"}, {"id": 10 ** 20, "pick": "yes"}):
            with self.subTest(sent=sent):   # not hers, or not there: she gets her own statement again, and nothing is answered
                answer = self.client.post(reverse("fact_game_answer"), sent)
                self.assertIn("updated in the meantime", answer.json()["card"])
        self.assertFalse(FactGameAnswer.objects.exclude(choice="").exists())

    def test_the_time_it_took_is_kept_within_reason(self):
        for sent, kept in (("42", 42), ("999999", 3600), ("-5", None), ("soon", None)):
            FactGameAnswer.objects.all().delete()
            self.send("yes", self.hand(self.anna), seconds=sent)
            self.assertEqual(FactGameAnswer.objects.get().seconds, kept)

    def test_your_reading(self):
        self.send("no", self.hand(self.anna))
        self.send("skip", self.hand(self.anna, fact_id="h2", source=SCHEDL))
        self.send("yes", self.hand(self.anna, kind="made", says=ALBA))
        self.update("remove", "h1", note="Not in the paper")
        page = self.client.get(reverse("fact_game")).content.decode()
        for part in ("Your reading", '<dd><span class="digit-group">2</span></dd>',
                     '<dd><span class="digit-group">0</span> of <span class="digit-group">1</span></dd>',
                     "<dd>+15 pts</dd>", "Not a proven reader yet", "you have 1",
                     "<strong>+60 pts</strong> &middot; validated", "first +45 pts: validated or updated by an editor", "<strong>−45 pts</strong> &middot; check",
                     "no points", "Skipped", "Host plant: <i>Pinus radiata"):
            self.assertIn(part, page)
        self.assertEqual(scored(FactGameAnswer.objects.get(player=self.anna, kind="made", choice="yes")), COST)

    def test_flag_control_is_gated_on_game_flag_area(self):
        from beetlesgallery.beetles_app.models import AreaGrant

        AreaGrant.objects.create(user=self.anna, area="game_flag", allowed=False)
        card = self.card("yes", fact_id="h2", source=SCHEDL)
        self.assertNotIn('data-testid="fg-flag"', card)

    def test_index_excludes_species_without_readable_http_sources(self):
        from beetlesgallery.beetles_app.models import KnowledgeEvidence, KnowledgeSource

        KnowledgeOpenGroup.objects.all().delete()
        cache.clear()
        # Create a species whose only fact has a database-record source and an unsafe JS URL (no DOI)
        from beetlesgallery.beetles_app.testing import make_taxon
        make_taxon("U-1", scientific_name="Unreadus solus", genus="Unreadus", species="solus", tribe="Testini", subfamily="Scolytinae")
        KnowledgeOpenGroup.objects.create(subject="genus:Unreadus")
        src_db = KnowledgeSource.objects.create(source_id="db:only", kind="database record", url="https://example.org/db")
        src_bad = KnowledgeSource.objects.create(source_id="web:bad", kind="website", url="javascript:alert(1)", doi="")
        f1 = KnowledgeFact.objects.create(fact_id="u1", subject="species:U-1", section="hosts", predicate="has_host",
                                          target="gbif:1", label="Pinus radiata D.Don", in_release=True)
        KnowledgeEvidence.objects.create(fact=f1, source=src_db, supports=True)
        KnowledgeEvidence.objects.create(fact=f1, source=src_bad, supports=True, url="javascript:alert(1)")
        cache.clear()
        self.assertFalse(fact_game.available())

    def test_group_exhaustion_finds_last_fact_and_prompts_group_change_when_empty(self):
        from beetlesgallery.beetles_app.models import GamePreference

        # Grant full unlocks so group filter and all sections stay active across answers
        GamePreference.objects.update_or_create(player=self.anna, defaults={"granted_perks": ["all"]})
        KnowledgeOpenGroup.objects.create(subject="genus:Otherus")
        cache.clear()
        # Otherus has 3 facts (o1, o2, o3). Answer o1 and o2 so only o3 remains, then ensure next_question finds o3
        self.ask(self.anna, "yes", fact_id="o1", source=WOOD)
        self.ask(self.anna, "yes", fact_id="o2", source=WOOD)
        with mock.patch.object(fact_game, "TRIES", 1), mock.patch.object(fact_game.random, "random", return_value=REAL):
            last = fact_game.next_question(self.anna, group="genus:Otherus", enforce_unlocks=True)
        self.assertIsNotNone(last)
        self.assertEqual(last.fact_id, "o3")
        cand = last.shown.get("candidate_index")
        self.say(last, f"opt:{cand}" if last.shown.get("style") == "mcq" and cand is not None else "yes")
        # Now Otherus is genuinely exhausted: card prompts changing Focus
        resp = self.client.post(reverse("fact_game_next"), {"group": "genus:Otherus"}).json()
        self.assertIn('data-testid="fg-nothing-left"', resp["card"])
        self.assertIn("Otherus (genus)", resp["card"])
        self.assertIn("Change Focus above to pick another group", resp["card"])

    def test_frontend_assets_include_busy_retry_shortcuts_and_mobile_layout(self):
        from pathlib import Path
        from django.conf import settings

        js = (Path(settings.BASE_DIR) / "beetlesgallery/static/js/fact_game.js").read_text(encoding="utf-8")
        css = (Path(settings.BASE_DIR) / "beetlesgallery/static/css/fact_game.css").read_text(encoding="utf-8")
        popups_css = (Path(settings.BASE_DIR) / "beetlesgallery/static/css/game_popups.css").read_text(encoding="utf-8")
        tpl = (Path(settings.BASE_DIR) / "beetlesgallery/templates/beetles/fact_game.html").read_text(encoding="utf-8")
        q_tpl = (Path(settings.BASE_DIR) / "beetlesgallery/templates/beetles/includes/fact_game_question.html").read_text(encoding="utf-8")
        r_tpl = (Path(settings.BASE_DIR) / "beetlesgallery/templates/beetles/includes/fact_game_result.html").read_text(encoding="utf-8")
        self.assertIn('card.setAttribute("aria-busy", "true")', js)
        self.assertIn('data-testid", "fg-retry"', js)
        self.assertIn("showEvents(body.events)", js)
        self.assertIn('root.classList.toggle("has-kbd"', js)
        self.assertIn('up: ["ArrowUp", "w"]', js)
        self.assertIn('down: ["ArrowDown", "s"]', js)
        self.assertIn('next: ["Enter", " "]', js)
        self.assertIn('skip: ["Delete", "End", "x"]', js)
        self.assertIn('back: ["Backspace", "z"]', js)
        self.assertIn('open: ["o"]', js)
        self.assertIn("event.repeat", js)
        self.assertIn("function stepPick(", js)
        self.assertIn('event.key === "Escape"', js)
        self.assertIn('data-home-url', js)
        self.assertIn('data-fg-preloaded', js)
        self.assertIn("function prefetchNext()", js)
        self.assertIn("function consumeNext(", js)
        self.assertIn("function clearPrefetch()", js)
        self.assertIn("AbortController", js)
        self.assertIn("function postNextOnly(signal)", js)
        self.assertIn("resetActiveFocus = function ()", js)
        self.assertIn("MASH_GUARD_MS", js)
        self.assertIn("scrollIntoView", js)
        self.assertIn("setTabLoading", js)
        self.assertIn('" Level " + r.level', js)
        self.assertNotIn('" L" +', js)
        self.assertIn('document.querySelector("dialog[open]")', js)
        self.assertIn("querySelector(\"[data-testid='fg-skip']\")", js)
        self.assertIn("querySelector(\"[data-testid='fg-open']\")", js)
        self.assertIn("flex-wrap: wrap", css)
        self.assertIn("#fg-card[aria-busy=\"true\"]", css)
        self.assertIn(".fg-totals-4", css)
        self.assertIn(".fg-option-none", css)
        self.assertIn(".fg-focus-btn", css)
        self.assertIn("#fact-game.fg-page", css)
        self.assertIn("#fact-game.has-kbd .kbd", css)
        self.assertIn("@media (pointer: coarse) { #fact-game.has-kbd .kbd { display: none; } }", css)
        self.assertIn("position: fixed", css)
        self.assertIn("z-index: 60", css)
        self.assertIn(".fg-header", css)
        self.assertIn(".fg-exit", css)
        self.assertIn(".fg-play-grid", css)
        self.assertIn("@media (min-width: 64rem)", css)
        self.assertIn("env(safe-area-inset-bottom", css)
        self.assertIn("scrollbar-width: none", css)
        self.assertIn("#374151", css)
        self.assertIn("#4b5563", popups_css)
        self.assertIn("#f59e0b", popups_css)
        self.assertIn("css/game_popups.css", tpl)
        self.assertIn("js/game_popups.js", tpl)
        for cls in (".fg-passed", ".fg-recall_right", ".fg-matched", ".fg-failed", ".fg-recall_wrong", ".fg-wrong_opt", ".fg-missed"):
            self.assertIn(cls, css)
        for src in (tpl, q_tpl, r_tpl):
            self.assertNotIn("&mdash;", src)
            self.assertNotIn("\u2014", src)
            self.assertNotIn("fg-kbd-hint", src)
        for cap in (
            '<kbd class="kbd" aria-hidden="true">Esc</kbd>',
            "Keyboard shortcuts",
            'include "beetles/includes/game_shortcuts_content.html"',
            'include "beetles/includes/game_progress_popover.html"',
        ):
            self.assertIn(cap, tpl)
        for cap in ('<kbd class="kbd" aria-hidden="true">O</kbd>', '<kbd class="kbd" aria-hidden="true">Enter</kbd>', '<kbd class="kbd" aria-hidden="true">X</kbd>'):
            self.assertIn(cap, q_tpl)
        self.assertIn('<kbd class="kbd" aria-hidden="true">Enter</kbd>', r_tpl)
        self.assertIn('class="fg-play-grid"', r_tpl)
        for blk in ("{% block site_notice %}{% endblock %}", "{% block mobile_header_tabs %}{% endblock %}",
                    "{% block section_tabs %}{% endblock %}"):
            self.assertIn(blk, tpl)

    def test_mode_bar_places_morphology_before_fact_check_and_answer_returns_progress(self):
        with (
            mock.patch("beetlesgallery.beetles_app.morph_game.available", return_value=True),
            mock.patch("beetlesgallery.beetles_app.fact_game_views._orient_url", return_value="/game/orientation/"),
        ):
            html = self.client.get(reverse("fact_game")).content.decode()
        bar_start = html.index('data-testid="gmp-list"')
        bar_end = html.index("</ul>", bar_start)
        bar = html[bar_start:bar_end]
        self.assertLess(bar.index(">Aspect<"), bar.index("Similarity"))
        self.assertLess(bar.index("Similarity"), bar.index(f">{game_levels.MORPH_LOCATE_NAME}<"))
        self.assertLess(bar.index(f">{game_levels.MORPH_LOCATE_NAME}<"), bar.index(">Fact Check<"))
        self.assertLess(bar.index(">Fact Check<"), bar.index(f">{game_levels.MORPH_PAIR_NAME}<"))

        row = FactGameAnswer.objects.filter(player=self.anna, choice="").first()
        self.assertIsNotNone(row)
        cand = row.shown.get("candidate_index")
        pick = f"opt:{cand}" if row.shown.get("style") == "mcq" and cand is not None else "none"
        resp = self.client.post(reverse("fact_game_answer"), {"id": row.pk, "pick": pick}).json()
        self.assertIn("progress", resp)
        self.assertEqual(
            set(resp["progress"]),
            {
                "today", "goal", "goal_met", "level_pct", "streak", "streak_step",
                "level", "level_name", "level_icon", "level_progress", "score", "next_at",
            },
        )

    def test_routine_next_does_not_wipe_game_preference_and_level_gate_blocks_when_defined(self):
        from beetlesgallery.beetles_app import game_levels
        from beetlesgallery.beetles_app.models import GamePreference

        # Level 1 player with saved GamePreference focus (but Fact Check open): routine POST /game/source/next/ must never wipe it
        GamePreference.objects.update_or_create(
            player=self.anna,
            defaults={"granted_perks": [], "kept_perks": ["fact_check"], "focus_rank": "genus", "focus_value": "Testus"},
        )
        self.assertEqual(self.client.post(reverse("fact_game_next")).status_code, 200)
        self.assertEqual(self.client.post(reverse("fact_game_next"), {"group": ""}).status_code, 200)
        pref = GamePreference.objects.get(player=self.anna)
        self.assertEqual((pref.focus_rank, pref.focus_value), ("genus", "Testus"))

        # Live server-side level gate blocks players without the Level 6 FACT_CHECK perk
        GamePreference.objects.filter(player=self.anna).update(granted_perks=[], kept_perks=[])
        with mock.patch.object(game_levels, "FACT_CHECK", "fact_check", create=True):
            self.assertRedirects(self.client.get(reverse("fact_game")), reverse("game_unlocks"), fetch_redirect_response=False)
            for ep in ("fact_game_next", "fact_game_answer", "fact_game_flag"):
                r = self.client.post(reverse(ep))
                self.assertEqual(r.status_code, 403)

    def test_daily_goal_hit_never_reemits_already_earned_non_timestamped_badges(self):
        from beetlesgallery.beetles_app.models import PlayerSkill

        # Anna already holds Naming expert ("expert" badge, before=None only) BEFORE playing Fact Check
        PlayerSkill.objects.create(player=self.anna, rank="genus", branch="Testus", judged=20, correct=19, proven=True)
        for fid, src in (("h1", WOOD), ("h2", SCHEDL), ("p1", WOOD)):
            self.ask(self.anna, "yes", fact_id=fid, source=src)
        r4 = self.hand(self.anna, fact_id="z1", source=WOOD)
        resp4 = self.client.post(reverse("fact_game_answer"), {"id": r4.pk, "pick": "yes"}).json()
        badge_titles = [e["title"] for e in resp4["events"] if e["kind"] == "badge"]
        self.assertIn("goal", [e["kind"] for e in resp4["events"]])
        self.assertNotIn("Trusted expert", badge_titles)
        self.assertNotIn("Royalty", badge_titles)

    def test_signed_points_groups_thousands_and_species_links_use_taxonomy_browser(self):
        from beetlesgallery.beetles_app.templatetags.fact_game_tags import signed_points

        self.assertEqual(signed_points(1200), "+1\u202f200")
        self.assertEqual(signed_points(-1250), "\u22121\u202f250")
        self.assertEqual(signed_points(45), "+45")
        self.assertEqual(signed_points(0), "0")

        row = self.hand(self.anna, fact_id="h1", source=WOOD)
        self.assertEqual(fact_game.species_link(row), f"{reverse('taxonomy_browser')}?species=T-1#kg-hosts")
        self.assertEqual(
            fact_game.species_link(row, subject="genus:Testus", section="places"),
            f"{reverse('taxonomy_browser')}?subfamily=Scolytinae&tribe=Testini&genus=Testus#kg-places",
        )

    def test_answer_denial_respects_game_flag_area_and_double_flag_is_refused(self):
        from beetlesgallery.beetles_app.models import AreaGrant

        AreaGrant.objects.create(user=self.anna, area="game_flag", allowed=False)
        denied = self.ask(self.anna, "absent", fact_id="h2", source=SCHEDL)
        self.assertEqual(denied.flag, "")
        self.assertFalse(KnowledgeVote.objects.exists())

        # Re-allow game_flag: first manual flag succeeds, second returns 400
        AreaGrant.objects.filter(user=self.anna, area="game_flag").delete()
        row = self.ask(self.anna, "yes", fact_id="h1", source=WOOD)
        first = self.client.post(reverse("fact_game_flag"), {"id": row.pk, "reason": "doubtful"})
        self.assertEqual(first.status_code, 200)
        second = self.client.post(reverse("fact_game_flag"), {"id": row.pk, "reason": "doubtful"})
        self.assertEqual(second.status_code, 400)
        self.assertIn("already flagged", second.json()["error"])


class FlagTests(ReadingCase):
    def setUp(self):
        super().setUp()
        from beetlesgallery.beetles_app.models import GamePreference

        GamePreference.objects.update_or_create(player=self.anna, defaults={"kept_perks": ["fact_check"]})
        self.client.force_login(self.anna)

    def flag(self, row, **data):
        return self.client.post(reverse("fact_game_flag"), {"id": row.pk, **data})

    def test_a_flag_is_a_question_this_vote_on_the_facts_page_with_its_reason(self):
        row = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        answer = self.flag(row, reason="needs_detail", text="Which part of the tree?")
        self.assertContains(answer, "Your flag shows beside the fact")
        vote = KnowledgeVote.objects.get()
        self.assertEqual((vote.fact_id, vote.user, vote.agrees, vote.reason), ("h2", self.anna, False, "needs_detail"))
        self.assertEqual(KnowledgeComment.objects.get().text, "Which part of the tree?")
        self.assertEqual(FactGameAnswer.objects.get().flag, "sent")
        self.assertContains(self.client.get(reverse("fact_card", args=["h2"])), "Which part of the tree?")   # beside the fact

    def test_a_settled_fact_can_still_be_flagged_after_the_result(self):
        self.settle()
        row = self.ask(self.anna, "absent", fact_id="h2", source=SCHEDL, kind="settled")
        self.assertFalse(KnowledgeVote.objects.exists())
        self.assertEqual(self.flag(row, reason="not_in_source").status_code, 200)
        self.assertEqual((KnowledgeVote.objects.get().reason, scored(row)), ("not_in_source", COST))   # the flag changes no points

    def test_what_is_refused(self):
        waiting, made = self.hand(self.anna), self.ask(self.anna, "no", kind="made", says=ALBA)
        skipped, theirs = self.ask(self.anna, "skip", fact_id="h2", source=SCHEDL), self.ask(self.ben, "yes", fact_id="p1")
        for row, why in ((waiting, "answer first"),   # it would tell a fact from a made-up statement
                         (skipped, "answer first"), (theirs, "answer first"), (made, "no fact to flag")):
            with self.subTest(row=row.pk):
                self.assertContains(self.flag(row, reason="not_in_source"), why, status_code=400)
        self.say(waiting, "yes")
        for data, why in (({}, "say why"), ({"reason": "because"}, "say why"), ({"reason": "other"}, "explain it")):
            with self.subTest(data=data):
                self.assertContains(self.flag(waiting, **data), why, status_code=400)
        self.assertEqual(self.client.post(reverse("fact_game_flag"), {"reason": "doubtful"}).status_code, 400)
        self.assertFalse(KnowledgeVote.objects.exists())

    def test_a_fact_of_a_group_that_was_closed_since_cannot_be_flagged(self):
        row = self.ask(self.anna, "yes")
        KnowledgeOpenGroup.objects.all().delete()
        self.assertContains(self.flag(row, reason="doubtful"), "not open", status_code=400)
        waiting = self.hand(self.anna, fact_id="h2", source=SCHEDL)
        self.assertEqual(self.say(waiting, "absent").flag, "")   # and a denial is saved all the same, only not sent
        self.assertFalse(KnowledgeVote.objects.exists())
