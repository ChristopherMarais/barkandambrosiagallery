"""
Tests for three connected Fact Check & Fact Flagging improvements:
1. Fact Check source-open gate: mcq & verify forms require opening the source first (source_opened="0" -> "1"),
   rejecting source_opened="0" with HTTP 400 and zero answer/verdict reveal while Skip and Memory checks still work.
2. Removal of "See the facts on the species page" (data-testid="fg-species") from Fact Check result & review cards.
3. Canonical shared #flag-fact-dialog modal across Fact Check (result card + Reading history + session Back review),
   Morphology game, Mixed mode, and aligned with Taxonomy Browser via knowledge_people.REASONS.
"""
from datetime import timedelta
from pathlib import Path
import re

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import fact_game, knowledge_people, morph_game
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer, FactGameReader
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    GamePreference,
    KnowledgeComment,
    KnowledgeFact,
    KnowledgeOpenGroup,
    KnowledgeVote,
)
from beetlesgallery.beetles_app.test_fact_game import SCHEDL, WOOD, ReadingCase
from beetlesgallery.beetles_app.test_fact_game_pages import REAL, draws
from beetlesgallery.beetles_app.test_morph_game import MorphGameBase

BASE = Path(settings.BASE_DIR) / "beetlesgallery"
TEMPLATES = BASE / "templates" / "beetles"
STATIC_JS = BASE / "static" / "js"
STATIC_CSS = BASE / "static" / "css"

_PROSE_DASH_RE = re.compile(r"\u2014|\u2013|&mdash;|&ndash;| - ")


class FactCheckSourceGateAndReviewTests(ReadingCase):
    def setUp(self):
        super().setUp()
        GamePreference.objects.update_or_create(player=self.anna, defaults={"kept_perks": ["fact_check"]})
        self.client.force_login(self.anna)

    def _make_mcq(self, fact_id="h1", source=WOOD):
        return fact_game._make(
            self.anna,
            fact_game._Asked(self.anna),
            fact_game._Index(),
            "species:T-1",
            "hosts",
            fact_game.REAL,
            fact_id=fact_id,
            source_id=source,
            style="mcq",
            level=1,
        )

    def test_mcq_and_verify_cards_start_locked_with_source_opened_zero_and_recall_does_not(self):
        with draws(REAL):
            next_resp = self.client.post(reverse("fact_game_next"))
        self.assertEqual(next_resp.status_code, 200)
        mcq_card = next_resp.json()["card"]
        self.assertIn('data-fg-needs-source="1"', mcq_card)
        self.assertIn('name="source_opened" value="0" data-fg-source-opened', mcq_card)
        self.assertIn('data-fg-source-locked="1"', mcq_card)
        self.assertIn('data-testid="fg-source-reminder"', mcq_card)
        self.assertIn('data-testid="fg-open"', mcq_card)

        # Verify fallback card carries the same hidden source_opened="0" gate
        FactGameAnswer.objects.all().delete()
        verify_row = self.hand(self.anna, fact_id="h2", source=SCHEDL)
        verify_row.shown = {**verify_row.shown, "style": "verify"}
        verify_row.save(update_fields=["shown"])
        self.assertEqual(fact_game.question(verify_row)["style"], "verify")
        verify_resp = self.client.post(reverse("fact_game_next"))
        verify_card = verify_resp.json()["card"]
        self.assertIn('data-fg-needs-source="1"', verify_card)
        self.assertIn('name="source_opened" value="0" data-fg-source-opened', verify_card)
        self.assertIn('data-fg-source-locked="1"', verify_card)

        # Recall card has no source link and no source_opened gate
        FactGameAnswer.objects.all().delete()
        self.settle()
        orig = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        FactGameAnswer.objects.filter(pk=orig.pk).update(answered_at=timezone.now() - timedelta(days=5))
        recall_row = fact_game.next_question(self.anna, mode="recall")
        self.assertIsNotNone(recall_row)
        self.assertFalse(recall_row.source_shown)
        recall_card = self.client.post(reverse("fact_game_next")).json()["card"]
        self.assertIn('data-testid="fg-recall"', recall_card)
        self.assertNotIn("source_opened", recall_card)
        self.assertNotIn("data-fg-needs-source", recall_card)

    def test_server_blocks_source_opened_zero_without_recording_or_leaking_and_allows_one(self):
        mcq = self._make_mcq(fact_id="h1", source=WOOD)
        cand = mcq.shown["candidate_index"]
        for bad_val in ("0", "", "false"):
            with self.subTest(source_opened=bad_val):
                res = self.client.post(
                    reverse("fact_game_answer"),
                    {"id": mcq.pk, "pick": f"opt:{cand}", "source_opened": bad_val},
                )
                self.assertEqual(res.status_code, 400)
                body = res.json()
                self.assertEqual(body["ok"], False)
                self.assertEqual(body["requires_source"], True)
                self.assertEqual(body["error"], "Open the source first before choosing an answer.")
                self.assertNotIn("card", body)
                self.assertNotIn("verdict", body)
                self.assertNotIn("points", body)
                mcq.refresh_from_db()
                self.assertEqual(mcq.choice, "")
                self.assertEqual(mcq.points, 0.0)
                self.assertFalse(FactGameReader.objects.filter(player=self.anna).exists())
                self.assertFalse(KnowledgeVote.objects.exists())

        # Same question succeeds once source_opened="1" is sent
        ok_res = self.client.post(
            reverse("fact_game_answer"),
            {"id": mcq.pk, "pick": f"opt:{cand}", "source_opened": "1"},
        )
        self.assertEqual(ok_res.status_code, 200)
        ok_body = ok_res.json()
        self.assertIn('data-testid="fg-result"', ok_body["card"])
        mcq.refresh_from_db()
        self.assertEqual(mcq.choice, FactGameAnswer.Choice.YES)
        self.assertGreater(FactGameReader.objects.get(player=self.anna).points, 0)

    def test_server_blocks_verify_source_opened_zero_and_allows_skip_and_recall(self):
        # Verify card rejects source_opened="0"
        verify = self.hand(self.anna, fact_id="h2", source=SCHEDL)
        blocked = self.client.post(
            reverse("fact_game_answer"),
            {"id": verify.pk, "pick": "yes", "source_opened": "0"},
        )
        self.assertEqual(blocked.status_code, 400)
        self.assertTrue(blocked.json()["requires_source"])
        verify.refresh_from_db()
        self.assertEqual(verify.choice, "")

        # Skip STILL works with source_opened="0"
        skipped = self.client.post(
            reverse("fact_game_answer"),
            {"id": verify.pk, "pick": "skip", "source_opened": "0"},
        )
        self.assertEqual(skipped.status_code, 200)
        verify.refresh_from_db()
        self.assertEqual(verify.choice, FactGameAnswer.Choice.SKIP)

        # Memory check (is_recall) works directly even if source_opened="0" is passed
        FactGameAnswer.objects.all().delete()
        self.settle()
        orig = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        FactGameAnswer.objects.filter(pk=orig.pk).update(answered_at=timezone.now() - timedelta(days=5))
        recall = fact_game.next_question(self.anna, mode="recall")
        self.assertIsNotNone(recall)
        rec_res = self.client.post(
            reverse("fact_game_answer"),
            {"id": recall.pk, "pick": "yes", "source_opened": "0"},
        )
        self.assertEqual(rec_res.status_code, 200)
        recall.refresh_from_db()
        self.assertEqual(recall.choice, FactGameAnswer.Choice.YES)

    def test_species_facts_link_removed_and_canonical_flag_modal_wired_on_result_and_review(self):
        page_resp = self.client.get(reverse("fact_game"))
        self.assertEqual(page_resp.status_code, 200)
        page_html = page_resp.content.decode("utf-8")

        # Canonical modal + session Back review button & dialog present on Fact Check
        self.assertIn('id="flag-fact-dialog"', page_html)
        self.assertIn('data-testid="flag-fact-dialog"', page_html)
        self.assertIn("Flag fact for review", page_html)
        self.assertIn("Why should reviewers check this fact?", page_html)
        self.assertIn("Submit flag", page_html)
        self.assertNotIn('id="fg-back-btn"', page_html)
        self.assertIn('data-testid="fg-back"', page_html)
        self.assertIn('id="fg-previous-dialog"', page_html)
        self.assertIn('flag_fact_modal.js', page_html)
        self.assertIn('flag_fact_modal.css', page_html)
        for value, label, hint in knowledge_people.REASONS:
            self.assertIn(f'value="{value}"', page_html)
            self.assertIn(label, page_html)
            self.assertIn(hint, page_html)

        # Answer an MCQ card with source_opened="1" (clear any preloaded row from GET page)
        FactGameAnswer.objects.all().delete()
        row = self._make_mcq(fact_id="h2", source=SCHEDL)
        cand = row.shown["candidate_index"]
        ans_resp = self.client.post(
            reverse("fact_game_answer"),
            {"id": row.pk, "pick": f"opt:{cand}", "source_opened": "1"},
        )
        self.assertEqual(ans_resp.status_code, 200)
        body = ans_resp.json()
        card = body["card"]
        reading_html = body["reading"]

        # "See the facts on the species page" is gone from result card and reading history
        self.assertNotIn("See the facts on the species page", card)
        self.assertNotIn('data-testid="fg-species"', card)
        self.assertNotIn("See the facts on the species page", reading_html)
        self.assertNotIn('data-testid="fg-species"', reading_html)

        # Result card uses canonical modal trigger button (no inline <details class="fg-flag">)
        self.assertNotIn('<details class="fg-flag"', card)
        self.assertIn('data-testid="fg-flag"', card)
        self.assertIn("data-flag-fact-open", card)
        self.assertIn(f'data-flag-url="{reverse("fact_game_flag")}"', card)
        self.assertIn(f'data-flag-row-id="{row.pk}"', card)
        self.assertIn(f'data-fg-row-id="{row.pk}"', card)
        self.assertIn("Flag this fact for review", card)

        # Reading history review ALSO exposes the exact same canonical flag button for the answered row
        self.assertIn('data-testid="fg-reading-flag"', reading_html)
        self.assertIn("data-flag-fact-open", reading_html)
        self.assertIn(f'data-flag-url="{reverse("fact_game_flag")}"', reading_html)
        self.assertIn(f'data-flag-row-id="{row.pk}"', reading_html)
        self.assertIn("Flag this fact for review", reading_html)

        # Flagging the fact via fact_game_flag succeeds and flips reading review to "Flagged for review"
        flag_resp = self.client.post(
            reverse("fact_game_flag"),
            {"id": row.pk, "reason": KnowledgeVote.Reason.DOUBTFUL, "text": "Needs a second source"},
        )
        self.assertEqual(flag_resp.status_code, 200)
        self.assertTrue(flag_resp.json()["ok"])
        self.assertEqual(KnowledgeVote.objects.get(fact_id="h2", user=self.anna).reason, KnowledgeVote.Reason.DOUBTFUL)
        self.assertEqual(KnowledgeComment.objects.get(fact_id="h2", user=self.anna).text, "Needs a second source")

        refreshed = self.client.get(reverse("fact_game")).content.decode("utf-8")
        self.assertIn('data-testid="fg-reading-flagged"', refreshed)
        self.assertIn("Flagged for review", refreshed)

    def test_revoking_game_flag_hides_modal_and_all_fact_check_flag_buttons(self):
        AreaGrant.objects.create(user=self.anna, area="game_flag", allowed=False)
        page_html = self.client.get(reverse("fact_game")).content.decode("utf-8")
        self.assertNotIn('id="flag-fact-dialog"', page_html)

        FactGameAnswer.objects.all().delete()
        row = self._make_mcq(fact_id="h2", source=SCHEDL)
        cand = row.shown["candidate_index"]
        ans = self.client.post(
            reverse("fact_game_answer"),
            {"id": row.pk, "pick": f"opt:{cand}", "source_opened": "1"},
        ).json()
        self.assertNotIn('data-testid="fg-flag"', ans["card"])
        self.assertNotIn('data-testid="fg-reading-flag"', ans["reading"])


class MorphologyAndTaxonomyFlagUnificationTests(MorphGameBase):
    def setUp(self):
        super().setUp()
        self.taxon, _, self.beetle = self._make_species_with_specimen(
            "M-1", "Morphus unus", genus="Morphus", aspect="dorsal", validated=True, with_file=True,
        )
        KnowledgeOpenGroup.objects.create(subject="genus:Morphus")
        self.fact = KnowledgeFact.objects.create(
            fact_id="mf1",
            subject="species:M-1",
            section=KnowledgeFact.Section.TRAITS,
            predicate="has_character_state",
            target="pronotum.surface",
            label="smooth and shining",
            group="pronotum",
            region="thorax",
            aspect="surface",
            statement="Morphus unus pronotum surface: smooth and shining",
            in_release=True,
        )
        self.client.force_login(self.player)

    def test_morphology_and_taxonomy_share_canonical_reasons_and_modal(self):
        # 1. Morphology page includes the exact canonical #flag-fact-dialog with identical reasons + hints
        page_resp = self.client.get(reverse("morph_game"))
        self.assertEqual(page_resp.status_code, 200)
        page_html = page_resp.content.decode("utf-8")
        self.assertIn('id="flag-fact-dialog"', page_html)
        self.assertIn('data-testid="flag-fact-dialog"', page_html)
        self.assertIn("Flag fact for review", page_html)
        self.assertIn("Why should reviewers check this fact?", page_html)
        self.assertIn("flag_fact_modal.js", page_html)
        self.assertIn("flag_fact_modal.css", page_html)
        for value, label, hint in knowledge_people.REASONS:
            self.assertIn(f'value="{value}"', page_html)
            self.assertIn(label, page_html)
            self.assertIn(hint, page_html)

        # 2. Answering a Morpho Locate card renders the canonical modal trigger button (no inline <details>)
        row = morph_game.next_question(self.player, submode="locate")
        self.assertIsNotNone(row)
        payload = (
            {"id": row.pk, "pick": "pin_slot:0"}
            if row.shown.get("mode") == "pin_review"
            else {"id": row.pk, "pick": "pin", "pin_x": "0.5", "pin_y": "0.5"}
        )
        ans_resp = self.client.post(
            reverse("morph_game_answer"),
            payload,
        )
        self.assertEqual(ans_resp.status_code, 200)
        res_card = ans_resp.json()["card"]
        self.assertNotIn('<details class="mg-flag"', res_card)
        self.assertIn('data-testid="mg-flag"', res_card)
        self.assertIn("data-flag-fact-open", res_card)
        self.assertIn(f'data-flag-url="{reverse("morph_game_flag")}"', res_card)
        self.assertIn(f'data-flag-row-id="{row.pk}"', res_card)
        self.assertIn("Flag this fact for review", res_card)

        # 3. Submitting "other" without a note returns clear 400 validation error
        bad_flag = self.client.post(
            reverse("morph_game_flag"),
            {"id": row.pk, "reason": KnowledgeVote.Reason.OTHER, "text": ""},
        )
        self.assertEqual(bad_flag.status_code, 400)
        self.assertIn("Please explain it in a note.", bad_flag.json()["error"])

        # 4. Submitting a valid flag records KnowledgeVote + KnowledgeComment
        ok_flag = self.client.post(
            reverse("morph_game_flag"),
            {"id": row.pk, "reason": KnowledgeVote.Reason.NEEDS_DETAIL, "text": "Only visible in males"},
        )
        self.assertEqual(ok_flag.status_code, 200)
        self.assertTrue(ok_flag.json()["ok"])
        vote = KnowledgeVote.objects.get(fact=self.fact, user=self.player)
        self.assertEqual(vote.reason, KnowledgeVote.Reason.NEEDS_DETAIL)
        self.assertEqual(KnowledgeComment.objects.get(fact=self.fact, user=self.player).text, "Only visible in males")

        # 5. Taxonomy Browser fact card uses the exact same knowledge_people.REASONS and copy
        tax_card = self.client.get(reverse("fact_card", args=[self.fact.fact_id])).content.decode("utf-8")
        self.assertIn("Why should reviewers check this fact?", tax_card)
        self.assertIn("Submit flag", tax_card)
        self.assertIn("Cancel", tax_card)
        for value, label, hint in knowledge_people.REASONS:
            self.assertIn(f'value="{value}"', tax_card)
            self.assertIn(label, tax_card)
            self.assertIn(hint, tax_card)

    def test_mixed_mode_includes_canonical_flag_fact_modal_and_source_gate(self):
        resp = self.client.get(reverse("game_play", args=["mixed"]))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn('id="flag-fact-dialog"', html)
        self.assertIn("flag_fact_modal.js", html)
        self.assertIn("js/fact_game.js", html)
        self.assertIn("window.FactGameCard.createHost(", html)
        fg_js = (STATIC_JS / "fact_game.js").read_text(encoding="utf-8")
        self.assertIn("Open the source first before choosing an answer.", fg_js)


class StaticJsAndCopyGuardsTests(SimpleTestCase):
    def test_js_enforces_source_gate_and_canonical_flag_modal_csrf(self):
        fg_js = (STATIC_JS / "fact_game.js").read_text(encoding="utf-8")
        ffm_js = (STATIC_JS / "flag_fact_modal.js").read_text(encoding="utf-8")

        # Fact Check JS enforces source-open gate on clicks, change, keys 1-5/Up/Down, and submit
        for token in (
            "Open the source first before choosing an answer.",
            "function needsSourceOpen(",
            "function markSourceOpened(",
            "function remindOpenSource(",
            "data-fg-source-opened",
            "fg-open-pulse",
            "fg-open-done",
            "Source opened",
            "openPreviousDialog",
            "flagfact:submitted",
        ):
            self.assertIn(token, fg_js)

        # Canonical modal JS supports all 4 CSRF sources + same-origin guard + Escape precedence
        for token in (
            'meta[name="csrf-token"]',
            'input[name="csrfmiddlewaretoken"]',
            "staging_csrftoken",
            "csrftoken",
            "safeSameOriginUrl",
            "flagfact:submitted",
            "window.FlagFactModal",
        ):
            self.assertIn(token, ffm_js)

    def test_zero_em_dashes_en_dashes_or_spaced_hyphens_in_touched_templates_and_js(self):
        html_files = (
            TEMPLATES / "fact_game.html",
            TEMPLATES / "includes" / "fact_game_question.html",
            TEMPLATES / "includes" / "fact_game_result.html",
            TEMPLATES / "includes" / "fact_game_reading.html",
            TEMPLATES / "includes" / "flag_fact_modal.html",
            TEMPLATES / "includes" / "fact_vote.html",
            TEMPLATES / "morph_game.html",
            TEMPLATES / "includes" / "morph_game_result.html",
        )
        js_files = (
            STATIC_JS / "flag_fact_modal.js",
            STATIC_JS / "fact_game.js",
        )
        comment_re = re.compile(r"\{#.*?#\}|\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}|/\*.*?\*/|<!--.*?-->", re.DOTALL)
        js_line_comment_re = re.compile(r"(^|[ \t])//[^\n]*", re.MULTILINE)
        js_string_re = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'')
        for path in html_files:
            cleaned = comment_re.sub("", path.read_text(encoding="utf-8"))
            with self.subTest(file=path.name):
                self.assertIsNone(_PROSE_DASH_RE.search(cleaned), f"Found prohibited dash in {path.name}")
        for path in js_files:
            cleaned = js_line_comment_re.sub(r"\1", comment_re.sub("", path.read_text(encoding="utf-8")))
            with self.subTest(file=path.name):
                self.assertNotIn("\u2014", cleaned)
                self.assertNotIn("\u2013", cleaned)
                for literal in js_string_re.findall(cleaned):
                    self.assertIsNone(_PROSE_DASH_RE.search(literal), f"Found prohibited dash in {path.name}: {literal}")
