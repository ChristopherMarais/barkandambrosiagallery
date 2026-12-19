"""
Tests for per-taxon Literature expertise in the game expertise tree and Focus support in Fact Check.
Uses only synthetic made-up facts from ReadingCase (never real knowledge-graph data).
"""
import html
import json
from datetime import timedelta

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from beetlesgallery.beetles_app import fact_game, game, game_trust
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer, FactGameReader, PlayerFactSkill
from beetlesgallery.beetles_app.models import GamePreference, KnowledgeOpenGroup, PlayerScore
from beetlesgallery.beetles_app.test_fact_game import SCHEDL, WOOD, ReadingCase
from beetlesgallery.beetles_app.test_fact_game_pages import REAL, draws
from beetlesgallery.beetles_app.testing import make_taxon


def text_of(page):
    return " ".join(html.unescape(strip_tags(page)).split())


class LiteratureExpertiseTreeTests(ReadingCase):
    """Literature expertise appears per taxon in the expertise tree with the same 6-band colour scale."""

    def setUp(self):
        super().setUp()
        make_taxon("P-1", scientific_name="Platus prima", genus="Platus", species="prima",
                   tribe="Platini", subfamily="Platypodinae")
        self.client.force_login(self.anna)

    def _node(self, tree, subfamily, tribe=None, genus=None):
        sub = next(s for s in tree["subfamilies"] if s["name"] == subfamily)
        if tribe is None:
            return sub
        tr = next(t for t in sub["tribes"] if t["name"] == tribe)
        if genus is None:
            return tr
        return next(g for g in tr["genera"] if g["name"] == genus)

    def test_lit_status_follows_the_exact_same_colour_bands(self):
        # Default GAME_TRUST_MIN_ACCURACY=0.9, FLOOR=0.5 -> bands: fair (<50%), decent (50-63%), good (63-77%), great (77%+)
        self.assertEqual(game_trust.lit_status(4, 4, False, 5), "unknown")
        self.assertEqual(game_trust.lit_status(2, 5, False, 5), "fair")
        self.assertEqual(game_trust.lit_status(3, 5, False, 5), "decent")
        self.assertEqual(game_trust.lit_status(7, 10, False, 5), "good")
        self.assertEqual(game_trust.lit_status(8, 10, False, 5), "great")
        self.assertEqual(game_trust.lit_status(9, 10, True, 5), "expert")
        # A proven Literature expert always renders as expert even if checks < min_shown under custom settings
        self.assertEqual(game_trust.lit_status(1, 1, True, 5), "expert")

    def test_expertise_tree_maps_literature_skills_per_taxon_and_surfaces_played_branches(self):
        # Anna plays ONLY Fact Check (zero image answers):
        # - Scolytinae: 25 sources, 10/10 checks, proven Literature expert
        # - Testini: 12 sources, 7/10 checks -> good
        # - Testus: 8 sources, 2/5 checks -> fair (independent of expert parent Scolytinae!)
        # - Otherini / Otherus: 6 sources, 2/2 checks -> unknown marker, still visible because >= min_shown sources checked
        FactGameReader.objects.create(player=self.anna, answers=31, checks=12, checks_right=11, proven=True)
        PlayerFactSkill.objects.bulk_create([
            PlayerFactSkill(player=self.anna, rank="subfamily", branch="Scolytinae",
                            checked=25, checks=10, checks_right=10, proven=True),
            PlayerFactSkill(player=self.anna, rank="tribe", branch="Testini",
                            checked=12, checks=10, checks_right=7, proven=False),
            PlayerFactSkill(player=self.anna, rank="genus", branch="Testus",
                            checked=8, checks=5, checks_right=2, proven=False),
            PlayerFactSkill(player=self.anna, rank="tribe", branch="Otherini",
                            checked=6, checks=2, checks_right=2, proven=False),
            PlayerFactSkill(player=self.anna, rank="genus", branch="Otherus",
                            checked=6, checks=2, checks_right=2, proven=False),
        ])

        tree = game_trust.expertise_tree(self.anna)
        self.assertEqual(tree["root"]["lit_status"], "expert")
        self.assertEqual((tree["root"]["lit_checked"], tree["root"]["lit_checks_right"], tree["root"]["lit_checks"]), (31, 11, 12))

        scol = self._node(tree, "Scolytinae")
        self.assertEqual((scol["status"], scol["apart_status"], scol["lit_status"]), ("unknown", "unknown", "expert"))
        testini = self._node(tree, "Scolytinae", "Testini")
        self.assertEqual(testini["lit_status"], "good")
        testus = self._node(tree, "Scolytinae", "Testini", "Testus")
        self.assertEqual(testus["lit_status"], "fair")
        otherus = self._node(tree, "Scolytinae", "Otherini", "Otherus")
        self.assertEqual(otherus["lit_status"], "unknown")
        self.assertEqual(otherus["lit_checked"], 6)

        # Platypodinae has no activity so its tribes stay hidden
        plat = self._node(tree, "Platypodinae")
        self.assertEqual(plat["lit_status"], "unknown")
        self.assertEqual(plat["tribes"], [])
        self.assertEqual(plat["hidden"], 1)

        # Rendered page shows the 3rd marker per taxon, screen-reader label for Literature expert, and counts
        resp = self.client.get(f"{reverse('game_expertise')}?panel=1")
        self.assertEqual(resp.status_code, 200)
        page = resp.content.decode()
        self.assertIn('data-testid="legend-literature"', page)
        self.assertIn('<span class="tree-lit mark-expert" title="Literature expert" role="img" aria-label="Literature expert"></span>', page)
        self.assertIn('<span class="tree-lit mark-good" title="Literature" aria-hidden="true"></span>', page)
        self.assertIn('<span class="tree-lit mark-fair" title="Literature" aria-hidden="true"></span>', page)
        self.assertIn('data-testid="lit-count"', page)
        words = text_of(page)
        self.assertIn("10/10 checks correct · 25 sources checked", words)
        self.assertIn("2/5 checks correct · 8 sources checked", words)

        # Another player's expertise page renders their per-taxon literature markers too
        self.client.force_login(self.ben)
        other_page = self.client.get(reverse("game_player_expertise", args=[self.anna.pk])).content.decode()
        self.assertIn('aria-label="Literature expert"', other_page)
        self.assertIn("25 sources checked", text_of(other_page))

    @override_settings(GAME_LIT_EXPERT_MIN_CHECKED=15, GAME_LIT_EXPERT_MIN_JUDGED=8, GAME_TRUST_MIN_ACCURACY=0.85)
    def test_what_it_takes_shows_live_literature_thresholds(self):
        expertise_words = text_of(self.client.get(f"{reverse('game_expertise')}?panel=1").content.decode())
        self.assertNotIn("Literature expert, in a taxon:", expertise_words)
        for url in (reverse("game_how"), reverse("game_home"), reverse("game_leaderboard")):
            with self.subTest(url=url):
                words = text_of(self.client.get(url).content.decode())
                self.assertIn("Literature expert, in a taxon: proven reader with at least 85% on 8 or more reading checks and 15 or more sources checked.", words)


class LiteratureFocusTests(ReadingCase):
    """Unified GamePreference Focus applies to Fact Check (reading, recall, UI, and syncing)."""

    def setUp(self):
        super().setUp()
        # Open the whole subfamily so both Testini/Testus and Otherini/Otherus have askable facts
        KnowledgeOpenGroup.objects.all().delete()
        KnowledgeOpenGroup.objects.create(subject="subfamily:Scolytinae")
        make_taxon("P-1", scientific_name="Platus prima", genus="Platus", species="prima",
                   tribe="Platini", subfamily="Platypodinae")
        cache.clear()
        self.client.force_login(self.anna)

    def _grant_focus(self, rank="", value="", perks=None):
        GamePreference.objects.update_or_create(
            player=self.anna,
            defaults={
                "granted_perks": perks if perks is not None else ["all"],
                "focus_rank": rank,
                "focus_value": value,
            },
        )

    def test_game_preference_focus_filters_reading_and_recall_in_check_the_source(self):
        # Focus on genus Otherus via GamePreference (same setting as /game/unlocks/ and Play)
        self._grant_focus("genus", "Otherus")
        self.assertEqual(game.player_focus(self.anna), ("genus", "Otherus"))

        # Every statement handed out by next_question() belongs to Otherus (species:O-1), never Testus
        seen = []
        with draws(REAL):
            for _ in range(10):
                row = fact_game.next_question(self.anna, enforce_unlocks=True)
                if row is None:
                    break
                seen.append(row)
                cand = row.shown.get("candidate_index")
                pick = f"opt:{cand}" if row.shown.get("style") == "mcq" and cand is not None else "yes"
                self.say(row, pick)
        self.assertEqual(len(seen), 3)
        self.assertEqual({r.subject for r in seen}, {"species:O-1"})

        # Tribe focus works too (tribe:Testini -> only Testus species)
        FactGameAnswer.objects.filter(player=self.anna).delete()
        self._grant_focus("tribe", "Testini")
        with draws(REAL):
            row = fact_game.next_question(self.anna, enforce_unlocks=True)
        self.assertIsNotNone(row)
        self.assertIn(row.subject, {"species:T-1", "species:T-2", "species:T-3"})

        # Recall checks also obey GamePreference focus
        self.settle("h2")
        old = timezone.now() - timedelta(days=fact_game.recall_delay_days() + 1)
        orig_t = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        orig_o = self.ask(self.anna, "yes", fact_id="o1", source=WOOD)
        FactGameAnswer.objects.filter(pk__in=[orig_t.pk, orig_o.pk]).update(answered_at=old)

        self._grant_focus("genus", "Otherus")
        rec = fact_game.next_question(self.anna, mode="recall")
        self.assertIsNotNone(rec)
        self.assertEqual(rec.subject, "species:O-1")

    def test_locked_game_preference_focus_is_ignored_until_unlocked(self):
        # Level 1 player with saved genus focus (not unlocked yet) -> focus ignored, asks freely
        GamePreference.objects.update_or_create(
            player=self.anna,
            defaults={"granted_perks": [], "focus_rank": "genus", "focus_value": "Otherus"},
        )
        self.assertIsNone(game.player_focus(self.anna))
        # Open only Testus and confirm Anna still gets a statement because her locked Platypodinae/Otherus focus doesn't apply
        KnowledgeOpenGroup.objects.all().delete()
        KnowledgeOpenGroup.objects.create(subject="genus:Testus")
        cache.clear()
        with draws(REAL):
            row = fact_game.next_question(self.anna, enforce_unlocks=True)
        self.assertIsNotNone(row)
        self.assertIn(row.subject, {"species:T-1", "species:T-2", "species:T-3"})

    def test_focus_set_on_unlocks_page_appears_and_applies_on_check_the_source_page(self):
        # Elevate Anna so all focus ranks are unlocked
        PlayerScore.objects.update_or_create(
            player=self.anna, defaults={"score": 5000.0, "rating": 0.9, "accuracy": 0.9, "judged": 80},
        )

        # Set focus to tribe:Otherini via the standard /game/unlocks/ form
        post_resp = self.client.post(reverse("game_unlocks"), {"focus_rank": "tribe", "focus_value": "Otherini"})
        self.assertRedirects(post_resp, reverse("game_unlocks"), fetch_redirect_response=False)

        # GET /game/source/ shows Otherini in the compact Focus button and in the Focus dialog state
        page = self.client.get(reverse("fact_game"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'data-testid="fg-focus-btn"')
        self.assertContains(page, 'data-testid="fg-focus-dialog"')
        self.assertContains(page, 'fg-focus-btn-active')
        self.assertContains(page, ">Otherini<")
        self.assertContains(page, 'name="group" value="tribe:Otherini"')

        # Initial POST /game/source/next/ returns an Otherus (tribe Otherini) statement
        with draws(REAL):
            resp = self.client.post(reverse("fact_game_next")).json()
        self.assertIn("Otherus solus", resp["card"])

        # Clearing Focus on /game/unlocks/ also clears it on /game/source/ (no stale session filter)
        self.client.post(reverse("game_unlocks"), {"focus_rank": "", "focus_value": ""})
        page_after = self.client.get(reverse("fact_game"))
        self.assertNotContains(page_after, ">Otherini<")
        self.assertNotContains(page_after, 'name="group" value="tribe:Otherini"')

    def test_focus_without_open_facts_shows_clear_focus_button_and_syncs_clearing(self):
        self._grant_focus("subfamily", "Platypodinae")

        # Platypodinae has no open facts -> empty card names Platypodinae (subfamily) with Clear focus button
        resp = self.client.post(reverse("fact_game_next")).json()
        self.assertIn('data-testid="fg-nothing-left"', resp["card"])
        self.assertIn("Platypodinae (subfamily)", resp["card"])
        self.assertIn('data-testid="fg-clear-focus"', resp["card"])

        # Clearing focus via fact_game_next updates GamePreference and immediately serves an open fact
        with draws(REAL):
            cleared = self.client.post(reverse("fact_game_next"), {"group": ""}).json()
        self.assertIn('data-testid="fg-question"', cleared["card"])
        pref = GamePreference.objects.get(player=self.anna)
        self.assertEqual((pref.focus_rank, pref.focus_value), ("", ""))

    def test_changing_group_in_check_the_source_syncs_game_preference_and_prefs_endpoint_works(self):
        self._grant_focus("", "")
        # Selecting genus:Otherus in Fact Check syncs GamePreference
        with draws(REAL):
            resp = self.client.post(reverse("fact_game_next"), {"group": "genus:Otherus"}).json()
        self.assertIn("Otherus solus", resp["card"])
        pref = GamePreference.objects.get(player=self.anna)
        self.assertEqual((pref.focus_rank, pref.focus_value), ("genus", "Otherus"))

        # Updating focus via /game/prefs/ (used by the Focus modal and Play sheet) updates Fact Check
        prefs_resp = self.client.post(
            reverse("game_prefs"),
            data=json.dumps({"focus_rank": "tribe", "focus_value": "Testini"}),
            content_type="application/json",
        )
        self.assertEqual(prefs_resp.status_code, 200)
        with draws(REAL):
            next_resp = self.client.post(reverse("fact_game_next")).json()
        self.assertIn("Testus", next_resp["card"])

    def test_unlocks_and_how_pages_note_focus_applies_to_fact_check(self):
        self.assertContains(self.client.get(reverse("game_unlocks")), "Applies to beetle games and Fact Check.")
        self.assertContains(self.client.get(reverse("game_how")), "It also applies to Fact Check.")

