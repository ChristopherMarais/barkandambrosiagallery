"""
Tests for unified Fact Check multiple-choice overhaul:
- Single unified multiple-choice Fact Check game (no separate sub-mode toggle)
- Minimalist card layout (no redundant species/fact-kind header; full-sentence italicized options;
  "None of the above are in the source" and "Skip" inside the radio list; single Answer button)
- Rich similarity-grounded, KG-verified, non-repeating distractors across all 5 generators
  (same species/different value, same partner/different species, same species/different fact type,
  same-source cross-paired, and popular wrong picks) + level-adaptive difficulty + partial-distractor MCQ
- Strict DB-persisted skip deferral (Pass 1 excludes all skipped sources; Pass 2.1 serves unseen facts
  from oldest-skipped source first with revisited notice; Pass 2.2 reopens oldest skipped row)
- Minimalist Focus modal, Info modal + How to play explaining Skip is only for inaccessible sources,
  and Fact Check topic focus synced with /game/unlocks/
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
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeOpenGroup,
    KnowledgeVote,
    PlayerScore,
    Taxon,
)
from beetlesgallery.beetles_app.test_fact_game import BONUS, COST, SCHEDL, WOOD, WORK, ReadingCase, stands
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
        like = KnowledgeFact.objects.get(pk="p1")
        near_countries = {"United States", "Canada"}
        far_countries = {"Germany", "France", "Italy", "Japan"}

        for lvl in (1, 2):
            picks = fact_game._wrong_names(self.page, like, WOOD, 3, self.index, level=lvl)
            self.assertEqual(len(picks), 3)
            labels = {p["label"] for p in picks}
            self.assertTrue(labels.issubset(far_countries), f"L{lvl} got {labels}")
            self.assertEqual(labels & near_countries, set())

        picks3 = fact_game._wrong_names(self.page, like, WOOD, 3, self.index, level=3)
        self.assertEqual(len(picks3), 3)
        labels3 = {p["label"] for p in picks3}
        self.assertGreaterEqual(len(labels3 & near_countries), 1)
        self.assertGreaterEqual(len(labels3 & far_countries), 1)

        picks4 = fact_game._wrong_names(self.page, like, WOOD, 3, self.index, level=4)
        self.assertEqual(len(picks4), 3)
        labels4 = {p["label"] for p in picks4}
        self.assertTrue(near_countries.issubset(labels4), f"L4 got {labels4}")

    def test_hosts_distractors_adapt_and_always_exclude_page_taken(self):
        like = KnowledgeFact.objects.get(pk="h1")
        forbidden = {"Pinus radiata D.Don", "Picea abies (L.) H.Karst.", "Quercus robur L.",
                     "Larix decidua Mill.", "Sorbus aucuparia L."}

        picks1 = fact_game._wrong_names(self.page, like, WOOD, 3, self.index, level=1)
        self.assertEqual(len(picks1), 3)
        labels1 = {p["label"] for p in picks1}
        self.assertEqual(labels1 & forbidden, set())
        self.assertNotIn("Abies alba Mill.", labels1)

        picks4 = fact_game._wrong_names(self.page, like, WOOD, 3, self.index, level=4)
        self.assertEqual(len(picks4), 3)
        labels4 = {p["label"] for p in picks4}
        self.assertEqual(labels4 & forbidden, set())
        self.assertIn("Abies alba Mill.", labels4)

        picks_legacy = fact_game._wrong_names(self.page, like, WOOD, 3, self.index)
        self.assertEqual(len(picks_legacy), 3)
        self.assertEqual({p["label"] for p in picks_legacy} & forbidden, set())

    def test_size_distractors_adapt_and_respect_apart(self):
        like = KnowledgeFact.objects.get(pk="z1")
        near_sizes = {"3–3.5 mm", "4–4.5 mm"}
        far_sizes = {"1–1.2 mm", "5–6 mm", "7–8 mm"}

        picks1 = fact_game._wrong_names(self.page, like, WOOD, 3, self.index, level=1)
        self.assertEqual(len(picks1), 3)
        self.assertEqual({p["label"] for p in picks1}, far_sizes)

        picks4 = fact_game._wrong_names(self.page, like, WOOD, 3, self.index, level=4)
        self.assertEqual(len(picks4), 3)
        self.assertTrue(near_sizes.issubset({p["label"] for p in picks4}))


class RichDistractorGeneratorsTests(ReadingCase):
    """All 5 similarity-grounded distractor generators, KG truth checks, zero-repeat per user, partial MCQ, and sentences."""

    def setUp(self):
        super().setUp()
        KnowledgeOpenGroup.objects.create(subject="genus:Otherus")
        cache.clear()

    def test_all_five_distractor_generators_produce_valid_kg_verified_false_facts(self):
        index = fact_game._Index()
        page = fact_game._Taxon("species:T-1")
        h1 = KnowledgeFact.objects.get(pk="h1")
        cand_key = fact_game._key("species:T-1", "hosts", WOOD, "", "name:pinus radiata")

        # Seed a popular wrong pick by Ben (a false option on T-1 hosts: Tilia cordata)
        pop_opt = fact_game._build_option(
            "species:T-1", "Testus unus", "hosts", "has_host", "Tilia cordata Mill.", "gbif:12", "Malvaceae",
        )
        FactGameAnswer.objects.create(
            player=self.ben,
            question=cand_key,
            kind="real",
            fact_id="h1",
            subject="species:T-1",
            section="hosts",
            predicate="has_host",
            source_id=WOOD,
            choice=FactGameAnswer.Choice.WRONG_OPT,
            picked=pop_opt["sentence"],
            source_shown=True,
            shown={"name": "Testus unus", "style": "mcq", "options": [pop_opt], "candidate_index": None, "picked_index": 0},
        )

        # Draw a wide pool at Level 4 so every generator has room to contribute
        distractors = fact_game._build_distractors(
            page, h1, WOOD, 20, index, asked=fact_game._Asked(self.anna), level=4, cand_key=cand_key,
        )
        gens_seen = {opt.get("gen") for opt in distractors}
        self.assertTrue(
            {"same_species", "same_partner", "diff_section", "same_source_cross", "popular_wrong"}.issubset(gens_seen),
            f"Expected all 5 generators, got {gens_seen}",
        )

        # Every single distractor MUST be genuinely FALSE in the KG for its own (subject, section)
        for opt in distractors:
            self.assertFalse(
                KnowledgeFact.objects.filter(subject=opt["subject"], section=opt["section"], label=opt["label"]).exists(),
                f"Distractor matched real KG fact: {opt}",
            )
            # Testus duo (species:T-2) has genus-only Pinus L. -> must NEVER be paired with Pinus radiata!
            if opt["subject"] == "species:T-2" and opt["section"] == "hosts":
                self.assertNotIn("Pinus", opt["text"])

        # Popular wrong pick is prioritized first at Level 4
        top3 = fact_game._build_distractors(
            page, h1, WOOD, 3, index, asked=fact_game._Asked(self.anna), level=4, cand_key=cand_key,
        )
        self.assertTrue(any(o["label"] == "Tilia cordata Mill." and o["subject"] == "species:T-1" for o in top3))

        # If an editor adds that popular wrong pick to the KG, it is immediately excluded!
        self.add("Tilia cordata Mill.", source="https://doi.org/10.1234/wood", subject="species:T-1")
        fresh_page = fact_game._Taxon("species:T-1")
        after_add = fact_game._build_distractors(
            fresh_page, h1, WOOD, 20, index, asked=fact_game._Asked(self.anna), level=4, cand_key=cand_key,
        )
        self.assertFalse(any(o["label"] == "Tilia cordata Mill." and o["subject"] == "species:T-1" for o in after_add))

    def test_same_false_fact_is_never_shown_twice_to_same_user_until_pool_exhausted(self):
        index = fact_game._Index()
        row1 = fact_game._make(
            self.anna, fact_game._Asked(self.anna), index, "species:T-1", "hosts", fact_game.REAL,
            fact_id="h1", source_id=WOOD, style="mcq", level=1,
        )
        self.assertEqual(row1.shown["style"], "mcq")
        c1 = row1.shown["candidate_index"]
        false_keys_1 = {
            fact_game._option_key(o["subject"], o["section"], o["label"], o["target"], o["group"], o["aspect"])
            for i, o in enumerate(row1.shown["options"]) if i != c1
        }
        self.assertEqual(len(false_keys_1), 3)

        # Round 2 for Anna on h2 -> none of round 1's false facts may reappear!
        asked2 = fact_game._Asked(self.anna)
        self.assertTrue(false_keys_1.issubset(asked2.seen_false))
        row2 = fact_game._make(
            self.anna, asked2, index, "species:T-1", "hosts", fact_game.REAL,
            fact_id="h2", source_id=SCHEDL, style="mcq", level=1,
        )
        self.assertEqual(row2.shown["style"], "mcq")
        c2 = row2.shown["candidate_index"]
        false_keys_2 = {
            fact_game._option_key(o["subject"], o["section"], o["label"], o["target"], o["group"], o["aspect"])
            for i, o in enumerate(row2.shown["options"]) if i != c2
        }
        self.assertEqual(len(false_keys_2), 3)
        self.assertEqual(false_keys_1 & false_keys_2, set())

    def test_partial_distractors_still_render_mcq_and_only_zero_falls_back_to_verify(self):
        # Keep ONLY h1 (species:T-1, Pinus radiata) and s1 (species:T-2, Abies alba) -> at most 2 valid distractors exist!
        KnowledgeFact.objects.exclude(pk__in=["h1", "s1"]).delete()
        cache.clear()
        index = fact_game._Index()
        row = fact_game._make(
            self.anna, fact_game._Asked(self.anna), index, "species:T-1", "hosts", fact_game.REAL,
            fact_id="h1", source_id=WOOD, style="mcq", level=1,
        )
        self.assertIsNotNone(row)
        self.assertEqual(row.shown["style"], "mcq")
        self.assertGreaterEqual(len(row.shown["options"]), 2)
        self.assertLessEqual(len(row.shown["options"]), 4)
        self.assertIn(row.shown["candidate_index"], range(len(row.shown["options"])))

        # Delete s1 too (literally 1 fact in entire DB, 0 distractors possible) -> falls back cleanly to verify
        FactGameAnswer.objects.all().delete()
        KnowledgeFact.objects.exclude(pk="h1").delete()
        KnowledgeEvidence.objects.exclude(fact_id="h1").delete()
        cache.clear()
        # Also ensure no sister species exist in Taxon so same_partner cannot synthesize a distractor
        Taxon.objects.exclude(valid_species_id="T-1").delete()
        row_verify = fact_game._make(
            self.anna, fact_game._Asked(self.anna), fact_game._Index(), "species:T-1", "hosts", fact_game.REAL,
            fact_id="h1", source_id=WOOD, style="mcq", level=1,
        )
        self.assertIsNotNone(row_verify)
        self.assertEqual(row_verify.shown["style"], "verify")

    def test_full_sentence_formatting_across_all_predicates(self):
        cases = [
            ("hosts", "has_host", "Pinus strobus L.", "gbif:100", "", "", "Ips pini has host plant Pinus strobus", True),
            ("hosts", "recorded_on_plant", "Abies balsamea Mill.", "gbif:101", "", "", "Ips pini was recorded on plant Abies balsamea", True),
            ("places", "occurs_in", "Germany", "country:DE", "", "", "Ips pini occurs in Germany", False),
            ("fungi", "has_fungal_associate", "Ophiostoma ips (Rumbold)", "gbif:102", "", "", "Ips pini has associated fungus Ophiostoma ips", True),
            ("organisms", "has_natural_enemy", "Thanasimus dubius (F.)", "gbif:103", "", "", "Ips pini has natural enemy Thanasimus dubius", True),
            ("organisms", "has_associated_organism", "Dendrolaelaps quadrisetus", "gbif:104", "", "", "Ips pini has associated organism Dendrolaelaps quadrisetus", True),
            ("size", "has_measurement", "3.5–4.2 mm", "", "body length", "", "Ips pini has body length 3.5–4.2 mm", False),
            ("size", "has_measurement", "3.5–4.2 mm", "", "body length", "female", "Ips pini (female) has body length 3.5–4.2 mm", False),
        ]
        for sec, pred, lbl, tgt, asp, sex, expected, italic in cases:
            with self.subTest(predicate=pred, sex=sex):
                opt = fact_game._build_option("species:I-1", "Ips pini", sec, pred, lbl, tgt, "", asp, sex)
                self.assertEqual(opt["sentence"], expected)
                disp = fact_game._option_display(opt)
                self.assertEqual(disp["italic"], italic)
                self.assertEqual(disp["species"], "Ips pini")

    def test_three_element_adjacency_distractors_cover_daughter_tribe_target_group_and_cross_section(self):
        from beetlesgallery.beetles_app.testing import make_taxon

        # Add a same-tribe species (different genus) and a fungal-family pair across distant species
        make_taxon("TR-1", scientific_name="Tribeus nearus", genus="Tribeus", species="nearus", tribe="Testini", subfamily="Scolytinae")
        f_ips = KnowledgeFact.objects.create(
            fact_id="f1", subject="species:T-1", section="fungi", predicate="has_fungal_associate",
            target="gbif:901", label="Ophiostoma ips (Rumbold)", group="Ophiostomataceae", in_release=True,
        )
        KnowledgeFact.objects.create(
            fact_id="f2", subject="species:O-1", section="fungi", predicate="has_fungal_associate",
            target="gbif:902", label="Ophiostoma minus (Hedgc.)", group="Ophiostomataceae", in_release=True,
        )
        genus_fact = KnowledgeFact.objects.create(
            fact_id="g1", subject="genus:Testus", section="hosts", predicate="has_host",
            target="gbif:1", label="Pinus radiata D.Don", group="Pinaceae", in_release=True,
        )
        cache.clear()
        index = fact_game._Index()
        adj = fact_game._Adjacency(index)

        # 1. Taxon neighborhood resolves same-genus, same-tribe, and higher-taxon daughters from cached adjacency
        daughters, same_genus, same_tribe = adj.related_species("species:T-1")
        self.assertEqual(daughters, [])
        self.assertIn("species:T-2", same_genus)
        self.assertIn("species:T-3", same_genus)
        self.assertIn("species:TR-1", same_tribe)
        g_daughters, _, _ = adj.related_species("genus:Testus")
        self.assertTrue({"species:T-1", "species:T-2", "species:T-3"}.issubset(set(g_daughters)))

        # 2. Higher-taxon fact swaps to a truth-checked daughter species (T-3 ok; T-1 already has Pinus radiata; T-2 has Pinus L.)
        genus_page = fact_game._Taxon("genus:Testus", adj=adj)
        g_distractors = fact_game._build_distractors(
            genus_page, genus_fact, WOOD, 20, index, asked=fact_game._Asked(self.anna), level=4, adj=adj,
        )
        daughter_swaps = [o for o in g_distractors if o.get("gen") == "same_partner"]
        self.assertTrue(any(o["subject"] == "species:T-3" and o["text"] == "Pinus radiata" for o in daughter_swaps))
        self.assertFalse(any(o["subject"] == "species:T-1" for o in daughter_swaps))
        self.assertFalse(any(o["subject"] == "species:T-2" for o in daughter_swaps))

        # 3. Same-family target swap + cross-section relationship swap via cached adjacency (even when target is only on distant O-1!)
        t1_page = fact_game._Taxon("species:T-1", adj=adj)
        f_distractors = fact_game._build_distractors(
            t1_page, f_ips, WOOD, 20, index, asked=fact_game._Asked(self.anna), level=4, adj=adj,
        )
        self.assertTrue(
            any(o.get("gen") == "same_species" and o["label"] == "Ophiostoma minus (Hedgc.)" for o in f_distractors),
            f"Expected same-family fungus distractor via _Adjacency, got {f_distractors}",
        )
        self.assertTrue(
            any(o.get("gen") == "diff_section" and o["section"] != "fungi" for o in f_distractors),
            f"Expected cross-section distractor, got {f_distractors}",
        )
        # Same-tribe swap appears in same_partner for species:T-1
        self.assertTrue(
            any(o.get("gen") == "same_partner" and o["subject"] == "species:TR-1" for o in f_distractors),
            f"Expected same-tribe beetle swap, got {f_distractors}",
        )


class UnifiedFactCheckGameplayTests(ReadingCase):
    """Unified multiple-choice card layout, zero leakage, scoring, consensus exclusion, flagging, and recall."""

    def setUp(self):
        super().setUp()
        for who in (self.anna, self.ben):
            GamePreference.objects.update_or_create(player=who, defaults={"kept_perks": ["fact_check"]})
        self.client.force_login(self.anna)

    def _make_mcq(self, player, draw=REAL, focus="", **kwargs):
        with draws(draw), mock.patch.object(fact_game._Index, "somewhere", return_value=("species:T-1", focus or "hosts")):
            return fact_game.next_question(player, focus=focus, **kwargs)

    def test_minimalist_card_layout_and_zero_leakage_across_real_made_and_settled(self):
        self.settle()
        shapes, kinds = [], []
        for draw in (REAL, MADE, KNOWN):
            FactGameAnswer.objects.all().delete()
            with draws(draw):
                resp = self.client.post(reverse("fact_game_next"), {"focus": "hosts"}).json()
            row = FactGameAnswer.objects.get()
            self.assertEqual(row.shown.get("style"), "mcq")
            self.assertEqual(len(row.shown.get("options", [])), 4)
            kinds.append(row.kind)
            if row.kind == "made":
                self.assertIsNone(row.shown.get("candidate_index"))
            else:
                self.assertIn(row.shown.get("candidate_index"), (0, 1, 2, 3))

            # question() exposes ONLY option index + structured display parts, NEVER candidate_index/kind/fact_id/gen
            q = fact_game.question(row)
            self.assertEqual(q["style"], "mcq")
            self.assertEqual(q["says"]["value"], "")
            self.assertEqual([o["index"] for o in q["options"]], [0, 1, 2, 3])
            for o in q["options"]:
                self.assertEqual(set(o.keys()), {"index", "species", "sex", "relation", "value", "italic"})

            card = resp["card"]
            # Minimalist layout: NO redundant species or fact-kind heading at top of card
            self.assertNotIn('<h2 class="fg-ask">', card)
            self.assertNotIn('<div class="card-label">Host plants</div>', card)
            # Source on left + unified multiple-choice radio list with None + dedicated Skip button beside Answer
            self.assertIn('data-testid="fg-open"', card)
            self.assertIn("Which of these does the source state?", card)
            self.assertIn('data-testid="fg-mcq-options"', card)
            self.assertIn('data-testid="fg-opt-none"', card)
            self.assertIn("None of the above are in the source", card)
            self.assertIn('data-testid="fg-answer"', card)
            self.assertIn('data-testid="fg-skip"', card)
            self.assertIn('<kbd class="kbd" aria-hidden="true">O</kbd>', card)
            self.assertNotIn('<kbd class="kbd" aria-hidden="true">1</kbd>', card)
            self.assertNotIn('<kbd class="kbd" aria-hidden="true">5</kbd>', card)
            self.assertIn('<kbd class="kbd" aria-hidden="true">Enter</kbd>', card)
            self.assertIn('<kbd class="kbd" aria-hidden="true">X</kbd>', card)
            self.assertNotIn("fg-kbd-hint", card)
            self.assertNotIn('data-testid="fg-opt-skip"', card)
            self.assertNotIn('data-testid="fg-no-access"', card)
            self.assertNotIn("&mdash;", card)
            # Full-sentence option with italicized beetle species
            self.assertIn("<i>Testus ", card)
            for secret in (row.source_id, row.question, "candidate_index", "kind", "check", "made", "settled", '"gen"'):
                self.assertNotIn(secret, card)
            if row.fact_id:
                self.assertNotIn(f'"{row.fact_id}"', card)

            cleaned = re.sub(r'name="csrfmiddlewaretoken" value="[^"]*"', "", card).replace(f'value="{row.pk}"', "")
            shapes.append(re.findall(r"<(?:input|button|label|form|fieldset|div)\b[^>]*>", cleaned))

        self.assertEqual(kinds, ["real", "made", "settled"])
        self.assertEqual(shapes[0], shapes[1])
        self.assertEqual(shapes[0], shapes[2])
        # 4 shuffled facts + None of the above = 5 radios, and 3 action buttons (Skip + Back + Submit)
        self.assertEqual(sum('type="radio"' in tag for tag in shapes[0]), 5)
        self.assertEqual(sum("<button " in tag for tag in shapes[0]), 3)

    def test_answering_candidate_confirms_saves_full_sentence_and_emits_events(self):
        row = self._make_mcq(self.anna, draw=REAL, focus="hosts")
        self.assertEqual(row.shown["style"], "mcq")
        cand = row.shown["candidate_index"]
        cand_sentence = row.shown["options"][cand]["sentence"]

        resp = self.client.post(reverse("fact_game_answer"), {"id": row.pk, "pick": f"opt:{cand}"}).json()
        row.refresh_from_db()
        self.assertEqual(row.choice, FactGameAnswer.Choice.YES)
        self.assertEqual(row.picked, cand_sentence)
        self.assertIn("Testus unus has host plant", row.picked)
        self.assertEqual(row.shown.get("picked_index"), cand)
        self.assertEqual(row.points, WORK)
        self.assertEqual(row.flag, "")
        self.assertIn('data-testid="fg-mcq-result"', resp["card"])
        self.assertIn("Your pick", resp["card"])
        self.assertEqual(resp["card"].count("Our record"), 1)
        self.assertNotIn('class="fg-says"', resp["card"])
        self.assertNotIn('class="fg-ask"', resp["card"])
        self.assertIn("None of the above are in the source", resp["card"])
        badge_titles = [e["title"] for e in resp["events"] if e["kind"] == "badge"]
        self.assertIn("First source", badge_titles)

    def test_answering_distractor_on_real_settled_sure_and_made_with_refund(self):
        # 1. REAL + distractor -> WRONG_OPT, right=False, proof=None, points=0.0, no auto-flag, crisp hint to flag for review + Taxonomy browser link
        real_row = self._make_mcq(self.anna, draw=REAL, focus="hosts")
        wrong_idx = next(i for i in range(len(real_row.shown["options"])) if i != real_row.shown["candidate_index"])
        wrong_sentence = real_row.shown["options"][wrong_idx]["sentence"]
        resp = self.client.post(reverse("fact_game_answer"), {"id": real_row.pk, "pick": f"opt:{wrong_idx}"}).json()
        real_row.refresh_from_db()
        self.assertEqual(real_row.choice, FactGameAnswer.Choice.WRONG_OPT)
        self.assertEqual(real_row.picked, wrong_sentence)
        self.assertEqual(stands(real_row), (False, "", None, 0.0))
        self.assertEqual(real_row.flag, "")
        self.assertFalse(KnowledgeVote.objects.exists())
        self.assertNotIn('class="fg-says"', resp["card"])
        self.assertNotIn('class="fg-ask"', resp["card"])
        self.assertNotIn('data-testid="fg-wrong-opt-hint"', resp["card"])
        self.assertNotIn("Did not match our record.", resp["card"])
        self.assertNotIn("Flag the fact for review below.", resp["card"])
        self.assertEqual(resp["card"].count("Our record"), 1)
        self.assertIn('data-testid="fg-flag"', resp["card"])
        self.assertIn('data-testid="fg-taxonomy-link"', resp["card"])
        self.assertIn(f"{reverse('taxonomy_browser')}?species=", resp["card"])
        self.assertNotIn("add it on the species page", resp["card"])
        self.assertNotIn("You picked", resp["card"])
        self.assertNotIn("That costs nothing.", resp["card"])
        self.assertNotIn("/taxonomy/species/", resp["card"])

        # 2. SETTLED + distractor -> WRONG_OPT, right=False, proof=False, points=COST (-35)
        self.settle()
        FactGameAnswer.objects.filter(player=self.ben).delete()
        settled_row = self._make_mcq(self.ben, draw=KNOWN, focus="hosts")
        self.assertEqual(settled_row.kind, "settled")
        wrong_s = next(i for i in range(len(settled_row.shown["options"])) if i != settled_row.shown["candidate_index"])
        fact_game.answer(self.ben, settled_row.pk, f"opt:{wrong_s}")
        self.assertEqual(stands(settled_row), (False, "editor", False, COST))

        # 3. SURE + distractor -> WRONG_OPT, right=False, proof=False, points=0.0
        sure_row = fact_game._make(
            self.carla, fact_game._Asked(self.carla), fact_game._Index(), "species:T-1", "hosts",
            fact_game.KNOWN, fact_id="h1", source_id=WOOD, style="mcq", level=1,
        )
        self.assertEqual(sure_row.kind, "sure")
        wrong_u = next(i for i in range(len(sure_row.shown["options"])) if i != sure_row.shown["candidate_index"])
        fact_game.answer(self.carla, sure_row.pk, f"opt:{wrong_u}")
        self.assertEqual(stands(sure_row), (False, "", False, 0.0))

        # 4. MADE + any option -> WRONG_OPT, COST (-45); adding that exact picked option on its subject gives retro-credit!
        made_row = self._make_mcq(self.dana, draw=MADE, focus="hosts")
        self.assertEqual(made_row.kind, "made")
        self.assertIsNone(made_row.shown["candidate_index"])
        # Pick a hosts option (possibly cross-species!) so self.add can add it cleanly
        host_idx = next(i for i, o in enumerate(made_row.shown["options"]) if o.get("section") == "hosts")
        picked_opt = made_row.shown["options"][host_idx]
        resp_made = fact_game.answer(self.dana, made_row.pk, f"opt:{host_idx}")[0]
        self.assertEqual(resp_made.choice, FactGameAnswer.Choice.WRONG_OPT)
        self.assertEqual(stands(made_row), (False, "", False, COST))
        src_url = f"https://doi.org/{made_row.source_id.partition(':')[2]}"
        self.add(picked_opt["text"], source=src_url, subject=picked_opt["subject"])
        self.assertEqual(stands(made_row), (True, "editor", None, WORK + BONUS))

    def test_answering_none_on_made_and_real_with_flagging(self):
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
        real_row = fact_game._make(
            self.anna, fact_game._Asked(self.anna), fact_game._Index(), "species:T-1", "hosts",
            fact_game.REAL, fact_id="h2", source_id=SCHEDL, style="mcq", level=1,
        )
        resp_r = self.client.post(
            reverse("fact_game_answer"),
            {"id": real_row.pk, "pick": "none", "text": "Larix laricina"},
        ).json()
        real_row.refresh_from_db()
        self.assertEqual((real_row.choice, real_row.picked, real_row.text, real_row.flag),
                         ("no", "none", "Larix laricina", "sent"))
        self.assertEqual(KnowledgeVote.objects.get(fact_id="h2").reason, "other")
        self.assertEqual(KnowledgeComment.objects.get().text, "The source says: Larix laricina")
        self.assertIn("went to the curators", resp_r["card"])

        # Unreliable reader -> flag is HELD, not SENT
        for _ in range(5):
            self.check(self.ben, False)
        held_row = fact_game._make(
            self.ben, fact_game._Asked(self.ben), fact_game._Index(), "species:T-1", "hosts",
            fact_game.REAL, fact_id="h2", source_id=SCHEDL, style="mcq", level=1,
        )
        fact_game.answer(self.ben, held_row.pk, "none")
        held_row.refresh_from_db()
        self.assertEqual((held_row.choice, held_row.flag, held_row.paid, held_row.points), ("absent", "held", False, 0.0))

    @override_settings(GAME_TRUST_MIN_JUDGED=2)
    def test_wrong_opt_is_excluded_from_settling_tallies(self):
        self.prove(self.ben, self.carla, self.dana)
        anna_yes = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        index = fact_game._Index()
        for reader in (self.ben, self.carla, self.dana):
            row = fact_game._make(
                reader, fact_game._Asked(reader), index, "species:T-1", "hosts", fact_game.REAL,
                fact_id="h2", source_id=SCHEDL, style="mcq", level=1,
            )
            wrong_idx = next(i for i in range(len(row.shown["options"])) if i != row.shown["candidate_index"])
            fact_game.answer(reader, row.pk, f"opt:{wrong_idx}")
        self.assertIsNone(fact_game._readers_settled(anna_yes.question, self.anna))
        anna_yes.refresh_from_db()
        self.assertEqual(anna_yes.settled, "")
        self.assertEqual(anna_yes.confidence, 0.6)
        looked = fact_game.look(anna_yes)
        self.assertEqual(looked["readers"], 0)

    def test_invalid_picks_refused_and_legacy_verify_rows_still_work(self):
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
        ok = self.client.post(reverse("fact_game_answer"), {"id": verify.pk, "pick": "yes"})
        self.assertEqual(ok.status_code, 200)

    def test_recall_mixes_in_naturally_when_due(self):
        self.settle()
        orig = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        FactGameAnswer.objects.filter(pk=orig.pk).update(answered_at=timezone.now() - timedelta(days=5))
        with mock.patch.object(fact_game.random, "random", return_value=0.0):
            resp = self.client.post(reverse("fact_game_next")).json()
        self.assertIn('data-testid="fg-recall"', resp["card"])


class SkipDeferralFocusAndInfoTests(ReadingCase):
    """Strict DB-persisted skip deferral (Pass 1 -> Pass 2.1 -> Pass 2.2), minimalist Focus, Info modal, and Unlocks sync."""

    def setUp(self):
        super().setUp()
        for who in (self.anna, self.ben):
            GamePreference.objects.update_or_create(player=who, defaults={"kept_perks": ["fact_check"]})
        self.client.force_login(self.anna)

    def _confirm_pick(self, row):
        if row.shown.get("style") == "mcq":
            cand = row.shown.get("candidate_index")
            return f"opt:{cand}" if cand is not None else "none"
        return "yes"

    def test_strict_db_persisted_skip_deferral_across_sessions_and_pass2_revisit(self):
        # 1. Anna skips p1 (WOOD) via HTTP POST (Skip radio inside multiple choice)
        p1_row = fact_game._make(
            self.anna, fact_game._Asked(self.anna), fact_game._Index(), "species:T-1", "places",
            fact_game.REAL, fact_id="p1", source_id=WOOD, style="mcq", level=1,
        )
        with draws(REAL):
            resp = self.client.post(reverse("fact_game_answer"), {"id": p1_row.pk, "pick": "skip"}).json()
        self.assertIn('data-testid="fg-question"', resp["card"])
        self.assertNotIn('data-testid="fg-revisited"', resp["card"])
        first_after_skip = FactGameAnswer.objects.filter(player=self.anna, choice="").get()
        self.assertEqual(first_after_skip.source_id, SCHEDL)

        # 2. Log out and log back in (fresh session!) -> DB deferral MUST still hold!
        self.client.logout()
        self.client.force_login(self.anna)

        # Pass 1: answer all 6 SCHEDL facts -> ZERO WOOD cards may appear until ALL 6 SCHEDL facts are done!
        schedl_facts = set()
        with draws(REAL):
            for _ in range(6):
                row = fact_game.next_question(self.anna)
                self.assertIsNotNone(row)
                self.assertEqual(row.source_id, SCHEDL)
                self.assertFalse(row.shown.get("revisited"))
                schedl_facts.add(row.fact_id)
                fact_game.answer(self.anna, row.pk, self._confirm_pick(row))
        self.assertEqual(schedl_facts, {"h1", "h2", "s3", "t1", "t2", "t3"})

        # 3. Pass 2.1: SCHEDL is completely exhausted -> unseen WOOD facts reappear with revisited notice!
        with draws(REAL):
            revisited_http = self.client.post(reverse("fact_game_next")).json()
        self.assertIn('data-testid="fg-revisited"', revisited_http["card"])
        self.assertIn("showing a source you skipped earlier", revisited_http["card"])
        pass21_row = FactGameAnswer.objects.filter(player=self.anna, choice="").get()
        self.assertEqual(pass21_row.source_id, WOOD)
        self.assertNotEqual(pass21_row.fact_id, "p1")   # skipped p1 stays deferred while other WOOD facts exist
        self.assertTrue(pass21_row.shown.get("revisited"))

        # Answer all 13 remaining unseen WOOD facts (19 total answered out of 20 ASKABLE; p1 is still skipped)
        wood_unseen = set()
        with draws(REAL):
            for _ in range(13):
                row = fact_game.next_question(self.anna)
                self.assertIsNotNone(row)
                self.assertEqual(row.source_id, WOOD)
                self.assertNotEqual(row.fact_id, "p1")
                self.assertTrue(row.shown.get("revisited"))
                wood_unseen.add(row.fact_id)
                fact_game.answer(self.anna, row.pk, self._confirm_pick(row))
        self.assertEqual(len(wood_unseen), 13)

        # 4. Pass 2.2: ALL unseen facts across ALL sources are exhausted -> reopens Anna's skipped p1 row!
        with draws(REAL):
            reopened = fact_game.next_question(self.anna)
        self.assertIsNotNone(reopened)
        self.assertEqual(reopened.pk, p1_row.pk)
        self.assertEqual(reopened.choice, "")
        self.assertIsNone(reopened.answered_at)
        self.assertTrue(reopened.shown.get("revisited"))

        # 5. Once Anna finally answers the reopened p1 row, the queue is genuinely empty (None)
        fact_game.answer(self.anna, reopened.pk, self._confirm_pick(reopened))
        with draws(REAL):
            self.assertIsNone(fact_game.next_question(self.anna))

    def test_pass2_revisits_oldest_skipped_source_first(self):
        # Skip WOOD earlier, then SCHEDL later -> both sources skipped -> Pass 2.1 must revisit WOOD first!
        r_wood = self.ask(self.anna, "skip", fact_id="p1", source=WOOD)
        r_schedl = self.ask(self.anna, "skip", fact_id="h2", source=SCHEDL)
        now = timezone.now()
        FactGameAnswer.objects.filter(pk=r_wood.pk).update(answered_at=now - timedelta(hours=2))
        FactGameAnswer.objects.filter(pk=r_schedl.pk).update(answered_at=now - timedelta(hours=1))

        with draws(REAL):
            next_row = fact_game.next_question(self.anna)
        self.assertIsNotNone(next_row)
        self.assertEqual(next_row.source_id, WOOD)
        self.assertTrue(next_row.shown.get("revisited"))

    def test_minimalist_focus_info_modal_how_page_and_unlocks_topic_sync(self):
        page = self.client.get(reverse("fact_game")).content.decode()
        self.assertNotIn('data-testid="fg-submode-bar"', page)
        self.assertIn('data-testid="fg-info-btn"', page)
        self.assertIn('data-info-dialog-open="fg-info-dialog"', page)
        self.assertIn('class="page-info-dialog"', page)
        self.assertIn("should only be used when you cannot access the source", page)
        self.assertIn("None of the above are in the source", page)
        self.assertIn("Keyboard shortcuts", page)
        self.assertNotIn('class="fg-focus"', page)
        self.assertNotIn('class="fg-more"', page)
        self.assertNotIn('data-testid="fg-pick-focus"', page)

        # How to play page also explains Skip is only for inaccessible sources
        how = self.client.get(reverse("game_how")).content.decode()
        self.assertIn("should only be used when you cannot access the source", how)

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
        self.assertIn("fg-focus-btn-active", page_hosts)
        self.assertIn(">Host plants<", page_hosts)

        # Posting a locked topic ("size" at Level 1) on /game/unlocks/ is safely ignored
        self.client.post(reverse("game_unlocks"), {"focus_rank": "", "focus_value": "", "fact_focus": "size"})
        self.assertEqual(self.client.session.get(fact_game_views.FOCUS), "")

        # With both taxon focus and topic focus active, Focus button summarizes both
        PlayerScore.objects.update_or_create(
            player=self.anna, defaults={"score": 5000.0, "rating": 0.9, "accuracy": 0.9, "judged": 80},
        )
        GamePreference.objects.update_or_create(
            player=self.anna, defaults={"focus_rank": "genus", "focus_value": "Testus"},
        )
        self.client.post(reverse("game_unlocks"), {"focus_rank": "genus", "focus_value": "Testus", "fact_focus": "places"})
        page_both = self.client.get(reverse("fact_game")).content.decode()
        self.assertIn("fg-focus-btn-active", page_both)
        self.assertIn(">Testus \u00b7 Distribution<", page_both)

        # When no readable KG facts exist (source_on=False), Unlocks hides Fact Check topic selector
        KnowledgeOpenGroup.objects.all().delete()
        KnowledgeFact.objects.all().delete()
        cache.clear()
        unlocks_closed = self.client.get(reverse("game_unlocks")).content.decode()
        self.assertNotIn('data-testid="unlocks-fact-focus"', unlocks_closed)

    def test_game_home_shows_compact_fact_check_card_in_game_split_when_available(self):
        from beetlesgallery.beetles_app.models import GamePreference

        # Grant Fact Check (Level 6 unlock) so we exercise the unlocked card states on Game Home
        GamePreference.objects.update_or_create(player=self.anna, defaults={"granted_perks": ["fact_check"]})
        # Unplayed state: card appears inside game-split with sm:grid-cols-4, links to /game/source/, no source-game-tile
        home = self.client.get(reverse("game_home")).content.decode()
        self.assertIn('data-testid="game-card-source"', home)
        self.assertIn("sm:grid-cols-4", home)
        self.assertIn(f'href="{reverse("fact_game")}"', home)
        self.assertIn('aria-label="Play Fact Check"', home)
        self.assertIn("Fact Check", home)
        self.assertIn("Not played yet", home)
        self.assertNotIn('data-testid="source-game-tile"', home)

        # Played with 1 open reading answer (no checks yet): shows checked count and points
        self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        home_checked = self.client.get(reverse("game_home")).content.decode()
        self.assertIn('data-testid="game-card-source"', home_checked)
        self.assertIn('<span class="digit-group">1</span> <span class="text-xs font-normal text-gray-500">checked</span>', home_checked)
        self.assertIn('<span class="digit-group">45</span> pts', home_checked)

        # Played with a scored check: shows check accuracy percentage and updated points
        self.check(self.anna, True)
        home_acc = self.client.get(reverse("game_home")).content.decode()
        self.assertIn('100% <span class="text-xs font-normal text-gray-500">accuracy</span>', home_acc)
        self.assertIn('<span class="digit-group">90</span> pts', home_acc)

        # Still visible when KnowledgeOpenGroup is empty as long as readable KG facts are loaded
        KnowledgeOpenGroup.objects.all().delete()
        cache.clear()
        home_no_groups = self.client.get(reverse("game_home")).content.decode()
        self.assertIn('data-testid="game-card-source"', home_no_groups)

        # Hidden when zero KG facts exist (not fact_game.available())
        KnowledgeFact.objects.all().delete()
        cache.clear()
        home_closed = self.client.get(reverse("game_home")).content.decode()
        self.assertNotIn('data-testid="game-card-source"', home_closed)
        self.assertIn("sm:grid-cols-4", home_closed)


class AntiCheatAndHygieneTests(ReadingCase):
    """Audit guarantees: anti-cheat tuple symmetry, focus/unlock/group scoping, multi-true invalidation, and distractor hygiene."""

    def setUp(self):
        super().setUp()
        KnowledgeOpenGroup.objects.create(subject="genus:Otherus")
        cache.clear()

    def test_modal_tuple_heuristic_cannot_distinguish_true_options_or_made_cards(self):
        from collections import Counter

        index = fact_game._Index()
        adj = fact_game._Adjacency(index)
        hits, real_cards, made_cards = 0, 0, 0
        real_sigs, made_sigs = Counter(), Counter()

        def option_signatures(opts):
            sp_c = Counter(o["subject"] for o in opts)
            pr_c = Counter((o["section"], o["predicate"]) for o in opts)
            tg_c = Counter(o["text"].casefold() for o in opts)
            return [(sp_c[o["subject"]], pr_c[(o["section"], o["predicate"])], tg_c[o["text"].casefold()]) for o in opts]

        for trial in range(40):
            FactGameAnswer.objects.filter(player=self.anna).delete()
            row = fact_game._make(
                self.anna, fact_game._Asked(self.anna), index, "species:T-1", "hosts",
                fact_game.REAL, fact_id="h1", source_id=WOOD, style="mcq", level=4, adj=adj,
            )
            self.assertIsNotNone(row)
            opts = row.shown["options"]
            if len(opts) != 4:
                continue
            real_cards += 1
            sigs = option_signatures(opts)
            real_sigs[tuple(sorted(sigs))] += 1
            # Every option on a symmetric 4-option card shares the exact same marginal-frequency vector
            self.assertEqual(len(set(sigs)), 1, f"Asymmetric REAL card on trial {trial}: {sigs}")
            # Modal-tuple heuristic (picking max-score option, tie-breaking to index 0) is near 25% chance
            best_idx = max(range(len(opts)), key=lambda i: sum(sigs[i]))
            if best_idx == row.shown["candidate_index"]:
                hits += 1

        for trial in range(30):
            FactGameAnswer.objects.filter(player=self.ben).delete()
            row = fact_game._make(
                self.ben, fact_game._Asked(self.ben), index, "species:T-1", "hosts",
                fact_game.MADE, fact_id="h1", source_id=WOOD, style="mcq", level=4, adj=adj,
            )
            self.assertIsNotNone(row)
            opts = row.shown["options"]
            if len(opts) != 4:
                continue
            made_cards += 1
            sigs = option_signatures(opts)
            made_sigs[tuple(sorted(sigs))] += 1
            self.assertEqual(len(set(sigs)), 1, f"Asymmetric MADE card on trial {trial}: {sigs}")

        self.assertGreaterEqual(real_cards, 30)
        self.assertGreaterEqual(made_cards, 25)
        self.assertLessEqual(hits / real_cards, 0.50, f"Modal-tuple solver too accurate: {hits}/{real_cards}")
        # MADE cards use the same symmetric signature family as REAL cards
        self.assertTrue(set(made_sigs.keys()).issubset(set(real_sigs.keys()) | {
            ((2, 4, 2),) * 4, ((4, 2, 1),) * 4, ((4, 4, 1),) * 4, ((1, 4, 4),) * 4,
        }))

    def test_focus_unlocks_and_group_scope_distractors_strictly(self):
        index = fact_game._Index()
        adj = fact_game._Adjacency(index)
        page = fact_game._Taxon("species:T-1", adj=adj)
        h1 = KnowledgeFact.objects.get(pk="h1")

        # 1. Explicit topic focus="hosts" completely suppresses diff_section
        focused = fact_game._build_distractors(
            page, h1, WOOD, 20, index, asked=fact_game._Asked(self.anna), level=4,
            allowed_sections={"hosts", "places", "size"}, focus="hosts", adj=adj,
        )
        self.assertTrue(focused)
        self.assertFalse(any(o.get("gen") == "diff_section" for o in focused))
        self.assertTrue(all(o["section"] == "hosts" for o in focused))

        # 2. Level 1 unlocked sections {"hosts", "places"} excludes locked "size"/"fungi"/"organisms"
        l1 = fact_game._build_distractors(
            page, h1, WOOD, 20, index, asked=fact_game._Asked(self.anna), level=1,
            allowed_sections={"hosts", "places"}, focus="", adj=adj,
        )
        self.assertTrue(l1)
        self.assertTrue(all(o["section"] in {"hosts", "places"} for o in l1))

        # 3. Taxon group focus restricts other-species distractors to group_subjects (no Otherus when focused on Testus)
        testus_subjects = {"species:T-1", "species:T-2", "species:T-3"}
        grouped = fact_game._build_distractors(
            page, h1, WOOD, 20, index, asked=fact_game._Asked(self.anna), level=4,
            group_subjects=testus_subjects, adj=adj,
        )
        self.assertTrue(grouped)
        self.assertTrue(all(o["subject"] in testus_subjects for o in grouped))

    def test_multi_true_pending_invalidation_and_row_still_live_and_verify_preservation(self):
        # 1. Editing a distractor species invalidates a pending MCQ card on T-1 whose options mention that species
        opt_other = fact_game._build_option(
            "species:T-3", "Testus tres", "hosts", "has_host", "Pinus radiata D.Don", "gbif:1", "Pinaceae",
        )
        pending = FactGameAnswer.objects.create(
            player=self.anna, question="q-multi-1", kind="real", fact_id="h1", subject="species:T-1",
            section="hosts", predicate="has_host", source_id=WOOD, source_shown=True,
            shown={"name": "Testus unus", "style": "mcq", "options": [opt_other], "candidate_index": None,
                   "statement": {"label": "Pinus radiata D.Don", "target": "gbif:1", "group": "Pinaceae", "text": "Pinus radiata"},
                   "citation": "Wood (1990)", "where": "p. 12", "link": "https://example.org/wood",
                   "source_kind": "paper", "aspect": "", "sex": ""},
        )
        self.add("Abies alba Mill.", source="https://doi.org/10.1234/wood", subject="species:T-3")
        self.assertFalse(FactGameAnswer.objects.filter(pk=pending.pk).exists())

        # 2. _row_still_live returns False if a stored distractor becomes true or the candidate fact was corrected
        skipped = fact_game._make(
            self.ben, fact_game._Asked(self.ben), fact_game._Index(), "species:T-1", "hosts",
            fact_game.REAL, fact_id="h1", source_id=WOOD, style="mcq", level=1,
        )
        fact_game.answer(self.ben, skipped.pk, "skip")
        skipped.refresh_from_db()
        self.assertTrue(fact_game._row_still_live(skipped))
        wrong_opt = next(o for i, o in enumerate(skipped.shown["options"]) if i != skipped.shown["candidate_index"] and o["section"] == "hosts")
        self.add(wrong_opt["text"], source="https://doi.org/10.1234/wood", subject=wrong_opt["subject"])
        self.assertFalse(fact_game._row_still_live(skipped))

        # 3. Intentional style="verify" fallback pending row is preserved by _Asked (not wiped as legacy)
        verify_row = self.hand(self.carla, fact_id="h2", source=SCHEDL)
        verify_row.shown["style"] = "verify"
        verify_row.save(update_fields=["shown"])
        asked = fact_game._Asked(self.carla)
        self.assertTrue(FactGameAnswer.objects.filter(pk=verify_row.pk).exists())
        self.assertIn((verify_row.pk, "hosts"), asked.pending)

    def test_distractor_hygiene_subdivision_country_higher_taxon_and_apart_intervals(self):
        # 1. _apart rejects overlapping intervals and non-positive values
        self.assertFalse(fact_game._apart("2.2–3.0 mm", ["2.0–2.5 mm"]))
        self.assertFalse(fact_game._apart("0 mm", ["2.0–2.5 mm"]))
        self.assertFalse(fact_game._apart("0–0 mm", ["2.0–2.5 mm"]))
        self.assertTrue(fact_game._apart("4.0–4.5 mm", ["2.0–2.5 mm"]))

        # 2. Subdivision distractor is rejected when its parent country is already recorded on the species
        t1_page = fact_game._Taxon("species:T-1")
        # T-1 has p1 = country:MX ("Mexico")
        self.assertFalse(t1_page.fits("places", "subdivision", "Jalisco", "", "Mexico"))
        self.assertTrue(t1_page.fits("places", "subdivision", "Bavaria", "", "Germany"))
        sf = fact_game._SubjectFacts(["species:T-1"], {"places"})
        self.assertFalse(sf.is_false("species:T-1", "places", "subdivision", "Jalisco", "subdivision:MX-JAL", "Mexico"))
        self.assertTrue(sf.is_false("species:T-1", "places", "subdivision", "Bavaria", "subdivision:DE-BY", "Germany"))

        # 3. Higher-taxon page.taken includes daughter species' facts so daughter hosts are not offered as false
        adj = fact_game._Adjacency(fact_game._Index())
        genus_page = fact_game._Taxon("genus:Testus", adj=adj)
        self.assertIn("name:pinus radiata", genus_page.taken)
        self.assertIn("name:picea abies", genus_page.taken)

