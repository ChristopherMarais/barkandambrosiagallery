"""
Tests for Fact Check overhaul & Spot the Fact multiple-choice game:
- Rename "Check the Source" -> "Fact Check"
- Sub-mode switcher (All / Verify a Fact / Spot the Fact) with session persistence
- Adaptive distractor selection by player level
- Spot the Fact MCQ card building, fallback, zero anti-cheat leakage, answering, scoring, consensus exclusion, and flagging
- Merged single Skip button with session-level skipped-source avoidance (capped at 200)
- Minimalist Focus modal, Info modal, and Fact Check topic focus inside /game/unlocks/
Uses only synthetic facts from ReadingCase (never real KG data).
"""
import re
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import fact_game, fact_game_views
from beetlesgallery.beetles_app.models import (
    FactGameAnswer,
    GamePreference,
    KnowledgeComment,
    KnowledgeFact,
    KnowledgeOpenGroup,
    KnowledgeVote,
    PlayerScore,
)
from beetlesgallery.beetles_app.test_fact_game import COST, SCHEDL, WOOD, WORK, ReadingCase, stands
from beetlesgallery.beetles_app.test_fact_game_pages import KNOWN, MADE, REAL, draws


class AdaptiveDistractorTests(ReadingCase):
    """_wrong_names adapts distractor difficulty to player level while respecting taken, fits, and _apart."""

    def setUp(self):
        super().setUp()
        # Open Otherus too so "anywhere" has other-genus distractors (e.g. JP in Asia, Tilia in Malvaceae, 7-8 mm)
        KnowledgeOpenGroup.objects.create(subject="genus:Otherus")
        cache.clear()
        self.index = fact_game._Index()
        self.page = fact_game._Taxon("species:T-1")

    def test_places_distractors_adapt_across_levels(self):
        # T-1 has p1 = Mexico (North America). Near = US, CA (North America); Far = DE, FR, IT (Europe), JP (Asia).
        like = KnowledgeFact.objects.get(pk="p1")
        near_countries = {"United States", "Canada"}
        far_countries = {"Germany", "France", "Italy", "Japan"}

        # Levels 1-2 prefer far (easy-to-exclude) countries first -> zero North American countries
        for lvl in (1, 2):
            picks = fact_game._wrong_names(self.page, like, WOOD, 3, self.index, level=lvl)
            self.assertEqual(len(picks), 3)
            labels = {p["label"] for p in picks}
            self.assertTrue(labels.issubset(far_countries), f"L{lvl} got {labels}")
            self.assertEqual(labels & near_countries, set())

        # Level 3 mixes near and far (1-2 near + 1-2 far)
        picks3 = fact_game._wrong_names(self.page, like, WOOD, 3, self.index, level=3)
        self.assertEqual(len(picks3), 3)
        labels3 = {p["label"] for p in picks3}
        self.assertGreaterEqual(len(labels3 & near_countries), 1)
        self.assertGreaterEqual(len(labels3 & far_countries), 1)

        # Level 4+ prefers near (hard-to-exclude) countries first -> includes both US and CA
        picks4 = fact_game._wrong_names(self.page, like, WOOD, 3, self.index, level=4)
        self.assertEqual(len(picks4), 3)
        labels4 = {p["label"] for p in picks4}
        self.assertTrue(near_countries.issubset(labels4), f"L4 got {labels4}")

    def test_hosts_distractors_adapt_and_always_exclude_page_taken(self):
        # T-1 has h1 = Pinus radiata (Pinaceae). Abies alba is Pinaceae (near); Fagus/Betula/Ulmus/Acer/Tilia are far.
        # Quercus robur (not_a_host), Larix decidua (h5), Sorbus aucuparia (h6), Picea abies (h2) are in page.taken.
        like = KnowledgeFact.objects.get(pk="h1")
        forbidden = {"Pinus radiata D.Don", "Picea abies (L.) H.Karst.", "Quercus robur L.",
                     "Larix decidua Mill.", "Sorbus aucuparia L."}

        picks1 = fact_game._wrong_names(self.page, like, WOOD, 3, self.index, level=1)
        self.assertEqual(len(picks1), 3)
        labels1 = {p["label"] for p in picks1}
        self.assertEqual(labels1 & forbidden, set())
        self.assertNotIn("Abies alba Mill.", labels1)   # Pinaceae avoided at Level 1

        picks4 = fact_game._wrong_names(self.page, like, WOOD, 3, self.index, level=4)
        self.assertEqual(len(picks4), 3)
        labels4 = {p["label"] for p in picks4}
        self.assertEqual(labels4 & forbidden, set())
        self.assertIn("Abies alba Mill.", labels4)      # Pinaceae preferred at Level 4+

        # Legacy level=None still works identically
        picks_legacy = fact_game._wrong_names(self.page, like, WOOD, 3, self.index)
        self.assertEqual(len(picks_legacy), 3)
        self.assertEqual({p["label"] for p in picks_legacy} & forbidden, set())

    def test_size_distractors_adapt_and_respect_apart(self):
        # T-1 has z1 = 2.0-2.5 mm (mid 2.25; within 2x = [1.125, 4.5]).
        # Near sizes: 3.0-3.5 (y1), 4.0-4.5 (y2). Far sizes: 1.0-1.2 (x2), 5.0-6.0 (x1), 7.0-8.0 (o3).
        like = KnowledgeFact.objects.get(pk="z1")
        near_sizes = {"3–3.5 mm", "4–4.5 mm"}
        far_sizes = {"1–1.2 mm", "5–6 mm", "7–8 mm"}

        picks1 = fact_game._wrong_names(self.page, like, WOOD, 3, self.index, level=1)
        self.assertEqual(len(picks1), 3)
        self.assertEqual({p["label"] for p in picks1}, far_sizes)

        picks4 = fact_game._wrong_names(self.page, like, WOOD, 3, self.index, level=4)
        self.assertEqual(len(picks4), 3)
        self.assertTrue(near_sizes.issubset({p["label"] for p in picks4}))


class SpotTheFactGameplayTests(ReadingCase):
    """Spot the Fact building, anti-cheat, fallback, answering, scoring, consensus exclusion, and flagging."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.anna)

    def _make_mcq(self, player, draw=REAL, focus="", **kwargs):
        with draws(draw), mock.patch.object(fact_game._Index, "somewhere", return_value=("species:T-1", focus or "hosts")):
            return fact_game.next_question(player, focus=focus, submode="spot", **kwargs)

    def test_spot_the_fact_does_not_give_itself_away_across_real_made_and_settled(self):
        # Remove genus-only host s4 (which intentionally falls back to verify) so every host fact has >= 4 distractors
        KnowledgeFact.objects.filter(pk="s4").delete()
        self.settle()
        shapes, kinds = [], []
        for draw in (REAL, MADE, KNOWN):
            FactGameAnswer.objects.all().delete()
            with draws(draw):
                resp = self.client.post(reverse("fact_game_next"), {"submode": "spot", "focus": "hosts"}).json()
            row = FactGameAnswer.objects.get()
            self.assertEqual(row.shown.get("style"), "mcq")
            self.assertEqual(len(row.shown.get("options", [])), 4)
            kinds.append(row.kind)
            if row.kind == "made":
                self.assertIsNone(row.shown.get("candidate_index"))
            else:
                self.assertIn(row.shown.get("candidate_index"), (0, 1, 2, 3))

            # question() exposes ONLY option indices + text + italic, NEVER candidate_index or statement value
            q = fact_game.question(row)
            self.assertEqual(q["style"], "mcq")
            self.assertEqual(q["says"]["value"], "")
            self.assertEqual([o["index"] for o in q["options"]], [0, 1, 2, 3])
            for o in q["options"]:
                self.assertEqual(set(o.keys()), {"index", "text", "italic"})

            card = resp["card"]
            self.assertIn('data-testid="fg-mcq-options"', card)
            self.assertIn('data-testid="fg-opt-none"', card)
            self.assertIn("None of these are in the source", card)
            self.assertNotIn('data-testid="fg-no-access"', card)
            for secret in (row.source_id, row.question, "candidate_index", "kind", "check", "made", "settled"):
                self.assertNotIn(secret, card)
            if row.fact_id:
                self.assertNotIn(f'"{row.fact_id}"', card)

            cleaned = re.sub(r'name="csrfmiddlewaretoken" value="[^"]*"', "", card).replace(f'value="{row.pk}"', "")
            shapes.append(re.findall(r"<(?:input|button|label|form|fieldset|div)\b[^>]*>", cleaned))

        self.assertEqual(kinds, ["real", "made", "settled"])
        self.assertEqual(shapes[0], shapes[1])
        self.assertEqual(shapes[0], shapes[2])
        self.assertEqual(sum('type="radio"' in tag for tag in shapes[0]), 5)

    def test_spot_the_fact_falls_back_to_verify_when_fewer_than_three_distractors_exist(self):
        # s4 (genus "Pinus L." on T-2) has zero other plant genera in the release -> falls back cleanly to verify
        asked = fact_game._Asked(self.anna)
        index = fact_game._Index()
        row = fact_game._make(self.anna, asked, index, "species:T-2", "hosts", fact_game.REAL, fact_id="s4", source_id=WOOD, style="mcq", level=1)
        self.assertIsNotNone(row)
        self.assertEqual(row.shown.get("style"), "verify")
        self.assertNotIn("options", row.shown)

    def test_answering_spot_the_fact_candidate_confirms_earns_points_and_emits_events(self):
        row = self._make_mcq(self.anna, draw=REAL, focus="hosts")
        self.assertEqual(row.shown["style"], "mcq")
        cand = row.shown["candidate_index"]
        cand_text = row.shown["options"][cand]["text"]

        resp = self.client.post(reverse("fact_game_answer"), {"id": row.pk, "pick": f"opt:{cand}"}).json()
        row.refresh_from_db()
        self.assertEqual(row.choice, FactGameAnswer.Choice.YES)
        self.assertEqual(row.picked, cand_text)
        self.assertEqual(row.shown.get("picked_index"), cand)
        self.assertEqual(row.points, WORK)
        self.assertEqual(row.flag, "")
        self.assertIn('data-testid="fg-mcq-result"', resp["card"])
        self.assertIn("Your answer", resp["card"])
        self.assertIn("Our record", resp["card"])
        # Live reward events fire for MCQ answers too (First source badge)
        badge_titles = [e["title"] for e in resp["events"] if e["kind"] == "badge"]
        self.assertIn("First source", badge_titles)

    def test_answering_spot_the_fact_distractor_on_real_settled_sure_and_made(self):
        # 1. REAL + distractor -> WRONG_OPT, right=False, proof=None, points=0.0, no flag, hint to add on species page
        real_row = self._make_mcq(self.anna, draw=REAL, focus="hosts")
        wrong_idx = next(i for i in range(4) if i != real_row.shown["candidate_index"])
        wrong_text = real_row.shown["options"][wrong_idx]["text"]
        resp = self.client.post(reverse("fact_game_answer"), {"id": real_row.pk, "pick": f"opt:{wrong_idx}"}).json()
        real_row.refresh_from_db()
        self.assertEqual(real_row.choice, FactGameAnswer.Choice.WRONG_OPT)
        self.assertEqual(real_row.picked, wrong_text)
        self.assertEqual(stands(real_row), (False, "", None, 0.0))
        self.assertEqual(real_row.flag, "")
        self.assertFalse(KnowledgeVote.objects.exists())
        self.assertIn('data-testid="fg-wrong-opt-hint"', resp["card"])
        self.assertIn("add it on the species page", resp["card"])

        # 2. SETTLED + distractor -> WRONG_OPT, right=False, proof=False, points=COST (-35)
        self.settle()
        FactGameAnswer.objects.filter(player=self.ben).delete()
        settled_row = self._make_mcq(self.ben, draw=KNOWN, focus="hosts")
        self.assertEqual(settled_row.kind, "settled")
        wrong_s = next(i for i in range(4) if i != settled_row.shown["candidate_index"])
        fact_game.answer(self.ben, settled_row.pk, f"opt:{wrong_s}")
        self.assertEqual(stands(settled_row), (False, "editor", False, COST))

        # 3. SURE + distractor -> WRONG_OPT, right=False, proof=False, points=0.0
        asked_c = fact_game._Asked(self.carla)
        sure_row = fact_game._make(self.carla, asked_c, fact_game._Index(), "species:T-1", "hosts", fact_game.KNOWN,
                                   fact_id="h1", source_id=WOOD, style="mcq", level=1)
        self.assertEqual(sure_row.kind, "sure")
        wrong_u = next(i for i in range(4) if i != sure_row.shown["candidate_index"])
        fact_game.answer(self.carla, sure_row.pk, f"opt:{wrong_u}")
        self.assertEqual(stands(sure_row), (False, "", False, 0.0))

        # 4. MADE + any option -> WRONG_OPT, right=False, proof=False, points=COST; adding picked option refunds penalty
        made_row = self._make_mcq(self.dana, draw=MADE, focus="hosts")
        self.assertEqual(made_row.kind, "made")
        self.assertIsNone(made_row.shown["candidate_index"])
        picked_opt = made_row.shown["options"][1]
        resp_made = fact_game.answer(self.dana, made_row.pk, "opt:1")[0]
        self.assertEqual(resp_made.choice, FactGameAnswer.Choice.WRONG_OPT)
        self.assertEqual(stands(made_row), (False, "", False, COST))
        # Editor adds that picked option with that source -> rescore refunds the -35 penalty to 0.0
        src_url = f"https://doi.org/{made_row.source_id.partition(':')[2]}"
        self.add(picked_opt["text"], source=src_url, subject=made_row.subject)
        self.assertEqual(stands(made_row), (False, "editor", None, 0.0))

    def test_answering_none_on_spot_the_fact_for_made_and_real_with_flagging(self):
        # MADE + none -> passes check (+15, proof=True), no flag
        made_row = self._make_mcq(self.anna, draw=MADE, focus="hosts")
        self.assertEqual(made_row.kind, "made")
        resp_m = self.client.post(reverse("fact_game_answer"), {"id": made_row.pk, "pick": "none"}).json()
        made_row.refresh_from_db()
        self.assertEqual((made_row.choice, made_row.picked, made_row.flag), ("absent", "none", ""))
        self.assertEqual(stands(made_row), (True, "", True, WORK))
        self.assertIn("all four options were made up", resp_m["card"])
        self.assertFalse(KnowledgeVote.objects.exists())

        # REAL + none + note -> choice=NO, flag=SENT, KnowledgeVote + KnowledgeComment created
        asked = fact_game._Asked(self.anna)
        real_row = fact_game._make(self.anna, asked, fact_game._Index(), "species:T-1", "hosts", fact_game.REAL,
                                   fact_id="h2", source_id=SCHEDL, style="mcq", level=1)
        resp_r = self.client.post(
            reverse("fact_game_answer"),
            {"id": real_row.pk, "pick": "none", "text": "Larix laricina"},
        ).json()
        real_row.refresh_from_db()
        self.assertEqual((real_row.choice, real_row.picked, real_row.text, real_row.flag),
                         ("no", "none", "Larix laricina", "sent"))
        self.assertEqual(KnowledgeVote.objects.get(fact_id="h2").reason, "other")
        self.assertEqual(KnowledgeComment.objects.get().text, "The source says: Larix laricina")
        self.assertIn("went to the editors", resp_r["card"])

        # Unreliable reader -> flag is HELD, not SENT
        for _ in range(5):
            self.check(self.ben, False)
        asked_b = fact_game._Asked(self.ben)
        held_row = fact_game._make(self.ben, asked_b, fact_game._Index(), "species:T-1", "hosts", fact_game.REAL,
                                   fact_id="h2", source_id=SCHEDL, style="mcq", level=1)
        fact_game.answer(self.ben, held_row.pk, "none")
        held_row.refresh_from_db()
        self.assertEqual((held_row.choice, held_row.flag, held_row.paid, held_row.points), ("absent", "held", False, 0.0))

    @override_settings(GAME_TRUST_MIN_JUDGED=2)
    def test_wrong_opt_is_excluded_from_settling_tallies(self):
        # Three proven readers pick a distractor on h2 -> must NEVER count as NO votes or settle h2 against it!
        self.prove(self.ben, self.carla, self.dana)
        anna_yes = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        index = fact_game._Index()
        for reader in (self.ben, self.carla, self.dana):
            row = fact_game._make(reader, fact_game._Asked(reader), index, "species:T-1", "hosts", fact_game.REAL,
                                  fact_id="h2", source_id=SCHEDL, style="mcq", level=1)
            wrong_idx = next(i for i in range(4) if i != row.shown["candidate_index"])
            fact_game.answer(reader, row.pk, f"opt:{wrong_idx}")
        self.assertIsNone(fact_game._readers_settled(anna_yes.question, self.anna))
        anna_yes.refresh_from_db()
        self.assertEqual(anna_yes.settled, "")
        self.assertEqual(anna_yes.confidence, 0.6)
        # look() also excludes WRONG_OPT from other-reader count
        looked = fact_game.look(anna_yes)
        self.assertEqual(looked["readers"], 0)

    def test_invalid_picks_are_refused_on_mcq_and_verify(self):
        mcq = self._make_mcq(self.anna, draw=REAL, focus="hosts")
        for bad in ("yes", "no", "absent", "wrong_opt", "opt:4", "opt:-1", "opt:abc", "opt:", ""):
            with self.subTest(style="mcq", pick=bad):
                r = self.client.post(reverse("fact_game_answer"), {"id": mcq.pk, "pick": bad})
                self.assertEqual(r.status_code, 400)
        verify = self.hand(self.ben)
        self.client.force_login(self.ben)
        for bad in ("opt:0", "none", "wrong_opt"):
            with self.subTest(style="verify", pick=bad):
                r = self.client.post(reverse("fact_game_answer"), {"id": verify.pk, "pick": bad})
                self.assertEqual(r.status_code, 400)


class SubmodeSkipFocusAndUnlocksTests(ReadingCase):
    """Sub-mode switcher persistence, merged Skip session exclusion, minimalist Focus modal, and Unlocks topic focus."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.anna)

    def test_submode_switcher_persists_in_session_and_switches_pending_cards(self):
        # Default submode is "" (All)
        page = self.client.get(reverse("fact_game")).content.decode()
        self.assertIn('data-testid="fg-submode-bar"', page)
        self.assertIn('data-testid="fg-submode-all" class="fg-submode-btn fg-submode-active"', page)

        # Switch to Verify a Fact -> persisted in session
        with draws(REAL):
            r_verify = self.client.post(reverse("fact_game_next"), {"submode": "verify"}).json()
        self.assertEqual(self.client.session.get("fact_game_submode"), "verify")
        self.assertIn('data-fg-style="verify"', r_verify["card"])

        # Switch to Spot the Fact while verify row is still pending -> returns an MCQ card!
        KnowledgeFact.objects.filter(pk="s4").delete()
        with draws(REAL):
            r_spot = self.client.post(reverse("fact_game_next"), {"submode": "spot", "focus": "hosts"}).json()
        self.assertEqual(self.client.session.get("fact_game_submode"), "spot")
        self.assertIn('data-fg-style="mcq"', r_spot["card"])

        # Reloading /game/source/ reflects persisted Spot the Fact selection
        page2 = self.client.get(reverse("fact_game")).content.decode()
        self.assertIn('data-testid="fg-submode-spot" class="fg-submode-btn fg-submode-active"', page2)

        # Recall is NOT mixed in when submode is "verify" or "spot", only under "" (All)
        FactGameAnswer.objects.all().delete()
        self.settle()
        orig = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        FactGameAnswer.objects.filter(pk=orig.pk).update(answered_at=timezone.now() - timedelta(days=5))
        with mock.patch.object(fact_game.random, "random", return_value=0.0):
            r_spot_no_recall = self.client.post(reverse("fact_game_next"), {"submode": "spot"}).json()
        self.assertNotIn('data-testid="fg-recall"', r_spot_no_recall["card"])
        FactGameAnswer.objects.filter(player=self.anna, choice="").delete()
        with mock.patch.object(fact_game.random, "random", return_value=0.0):
            r_all_recall = self.client.post(reverse("fact_game_next"), {"submode": ""}).json()
        self.assertIn('data-testid="fg-recall"', r_all_recall["card"])

    def test_merged_skip_records_skipped_source_in_session_avoids_it_and_caps_at_200(self):
        # Hand Anna a WOOD statement, skip it -> WOOD is added to session["fact_game_skipped_sources"]
        row = self.hand(self.anna, fact_id="p1", source=WOOD)
        with draws(REAL):
            resp = self.client.post(reverse("fact_game_answer"), {"id": row.pk, "pick": "skip"}).json()
        self.assertEqual(self.client.session.get("fact_game_skipped_sources"), [WOOD])
        # Next card handed out avoids WOOD and uses SCHEDL instead
        pending = FactGameAnswer.objects.filter(player=self.anna, choice="").get()
        self.assertEqual(pending.source_id, SCHEDL)
        self.assertIn('data-testid="fg-question"', resp["card"])
        self.assertNotIn('data-testid="fg-no-access"', resp["card"])

        # Cap check: list never grows beyond 200 entries
        session = self.client.session
        session[fact_game_views.SKIPPED_SOURCES] = [f"doi:10.1/{i}" for i in range(250)]
        session.save()
        row2 = self.hand(self.anna, fact_id="h2", source=SCHEDL)
        self.client.post(reverse("fact_game_answer"), {"id": row2.pk, "pick": "skip"})
        stored = self.client.session.get(fact_game_views.SKIPPED_SOURCES)
        self.assertEqual(len(stored), 200)
        self.assertEqual(stored[-1], SCHEDL)

    def test_minimalist_focus_button_info_modal_and_unlocks_topic_sync(self):
        # Info button is uniform icon-only fi-rr-info opening standardized page-info-dialog
        page = self.client.get(reverse("fact_game")).content.decode()
        self.assertIn('data-testid="fg-info-btn"', page)
        self.assertIn('data-info-dialog-open="fg-info-dialog"', page)
        self.assertIn('class="page-info-dialog"', page)
        self.assertIn("Verify a Fact", page)
        self.assertIn("Spot the Fact", page)
        self.assertNotIn('class="fg-focus"', page)
        self.assertNotIn('class="fg-more"', page)
        self.assertNotIn('data-testid="fg-pick-focus"', page)

        # Unlocks page shows Fact Check topic selector when source_on is True
        unlocks_page = self.client.get(reverse("game_unlocks")).content.decode()
        self.assertIn('data-testid="unlocks-fact-focus"', unlocks_page)
        self.assertIn("Fact Check topic", unlocks_page)
        self.assertIn("Size (Level 2)", unlocks_page)

        # Posting unlocked topic "hosts" on /game/unlocks/ persists to session and shows on /game/source/ Focus button
        post_resp = self.client.post(reverse("game_unlocks"), {"focus_rank": "", "focus_value": "", "fact_focus": "hosts"})
        self.assertRedirects(post_resp, reverse("game_unlocks"), fetch_redirect_response=False)
        self.assertEqual(self.client.session.get(fact_game_views.FOCUS), "hosts")

        page_hosts = self.client.get(reverse("fact_game")).content.decode()
        self.assertIn("Focus &middot; Host plants", page_hosts)

        # Posting a locked topic ("size" at Level 1) on /game/unlocks/ is safely ignored
        self.client.post(reverse("game_unlocks"), {"focus_rank": "", "focus_value": "", "fact_focus": "size"})
        self.assertEqual(self.client.session.get(fact_game_views.FOCUS), "")

        # With both taxon focus and topic focus active, Focus button summarizes both
        PlayerScore.objects.update_or_create(player=self.anna, defaults={"score": 5000.0, "rating": 0.9})
        GamePreference.objects.update_or_create(
            player=self.anna, defaults={"focus_rank": "genus", "focus_value": "Testus"},
        )
        self.client.post(reverse("game_unlocks"), {"focus_rank": "genus", "focus_value": "Testus", "fact_focus": "places"})
        page_both = self.client.get(reverse("fact_game")).content.decode()
        self.assertIn("Focus &middot; Testus \u00b7 Distribution", page_both)

        # When no groups are open (source_on=False), Unlocks hides Fact Check topic selector
        KnowledgeOpenGroup.objects.all().delete()
        cache.clear()
        unlocks_closed = self.client.get(reverse("game_unlocks")).content.decode()
        self.assertNotIn('data-testid="unlocks-fact-focus"', unlocks_closed)
