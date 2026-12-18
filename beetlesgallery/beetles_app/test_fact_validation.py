"""
Comprehensive tests for First-Class Fact Validation in Taxonomy Edit and
consistent "Validated" terminology across Facts and Fact Check.

Uses strictly synthetic fictional taxa and facts (never real knowledge-graph data).
"""
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from beetlesgallery.beetles_app import (
    areas,
    fact_game,
    knowledge,
    knowledge_edits as edits,
    knowledge_key_builder,
    taxonomy_cache,
)
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    FactGameAnswer,
    FactGameReader,
    KnowledgeEdit,
    KnowledgeFact,
    KnowledgeVote,
    PlayerScore,
    TaxonEditLock,
)
from beetlesgallery.beetles_app.test_fact_game import BONUS, SCHEDL, WORK, ReadingCase
from beetlesgallery.beetles_app.test_fact_game_pages import KNOWN, REAL, draws
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, small_release

User = get_user_model()


def _grant(user, *area_keys, allowed=True):
    for key in area_keys:
        AreaGrant.objects.update_or_create(user=user, area=key, defaults={"allowed": allowed})
    for attr in ("_granted_areas", "_removed_areas", "_switch_levels"):
        user.__dict__.pop(attr, None)


@override_settings(FACTS_IN_BACKGROUND=False)
class FactValidationWorkflowTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        taxonomy_cache.clear_local_cache()
        self.load(small_release())
        self.editor = User.objects.create_user("val_editor", password="pw")
        _grant(self.editor, areas.FACTS)
        self.hosts_editor = User.objects.create_user("val_hosts_ed", password="pw")
        _grant(self.hosts_editor, areas.FACTS_HOSTS)
        self.places_editor = User.objects.create_user("val_places_ed", password="pw")
        _grant(self.places_editor, areas.FACTS_PLACES)
        self.species_editor = User.objects.create_user("val_species_ed", password="pw")
        _grant(self.species_editor, areas.SPECIES)
        self.email_editor = User.objects.create_user("curator@example.org", password="pw")
        _grant(self.email_editor, areas.FACTS)
        self.flagger = User.objects.create_user("val_flagger", password="pw")

    def test_permissions_lock_and_ajax_or_html_validation_toggle(self):
        url = reverse("fact_validate", args=["f1"])

        # Visitor -> redirect to login
        self.client.logout()
        self.assertRedirectsToLogin(self.client.post(url, {"action": "validate"}))

        # Basic account -> 403
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(url, {"action": "validate"}).status_code, 403)

        # Species-only editor -> 403 (passes TAXONOMY_EDIT_AREAS, refused by can_edit_section)
        self.client.force_login(self.species_editor)
        denied_species = self.client.post(
            url, {"action": "validate"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest", HTTP_ACCEPT="application/json"
        )
        self.assertEqual(denied_species.status_code, 403)
        self.assertFalse(denied_species.json()["ok"])

        # Places-only editor cannot validate a hosts fact (f1)
        self.client.force_login(self.places_editor)
        denied_section = self.client.post(url, {"action": "validate"})
        self.assertEqual(denied_section.status_code, 403)
        self.assertContains(denied_section, "Edit host plants", status_code=403)
        self.assertFalse(KnowledgeEdit.objects.filter(kind=KnowledgeEdit.Kind.VALIDATE).exists())

        # Taxon lock held by another editor -> 409 Conflict (both JSON and HTML)
        TaxonEditLock.objects.create(subject="species:T-1", locked_by=self.editor)
        self.client.force_login(self.hosts_editor)
        locked_json = self.client.post(
            url, {"action": "validate"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest", HTTP_ACCEPT="application/json"
        )
        self.assertEqual(locked_json.status_code, 409)
        self.assertIn("locked for editing", locked_json.json()["error"])

        locked_html = self.client.post(url + "?edit=1", {"action": "validate", "card": "1"})
        self.assertEqual(locked_html.status_code, 409)
        self.assertContains(locked_html, "locked for editing", status_code=409)
        self.assertFalse(KnowledgeEdit.objects.filter(kind=KnowledgeEdit.Kind.VALIDATE).exists())

        # Invalid or missing action -> 400
        TaxonEditLock.objects.filter(subject="species:T-1").delete()
        bad_action = self.client.post(
            url, {"action": "bogus"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest", HTTP_ACCEPT="application/json"
        )
        self.assertEqual(bad_action.status_code, 400)
        self.assertFalse(bad_action.json()["ok"])

        # Own lock -> allowed! Validate via AJAX JSON
        TaxonEditLock.objects.create(subject="species:T-1", locked_by=self.hosts_editor)
        ok_json = self.client.post(
            url,
            {"action": "validate", "note": "Checked original specimen plate"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(ok_json.status_code, 200)
        payload = ok_json.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["fact_id"], "f1")
        self.assertTrue(payload["validated"])
        self.assertEqual(payload["validated_by"], "val_hosts_ed")
        self.assertIn("Validated by val_hosts_ed", payload["title"])

        # Idempotent re-validate creates no duplicate KnowledgeEdit row
        again_json = self.client.post(
            url, {"action": "validate"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest", HTTP_ACCEPT="application/json"
        )
        self.assertEqual(again_json.status_code, 200)
        self.assertTrue(again_json.json()["validated"])
        self.assertEqual(
            KnowledgeEdit.objects.filter(
                fact_id="f1", kind=KnowledgeEdit.Kind.VALIDATE, status=KnowledgeEdit.Status.ACCEPTED
            ).count(),
            1,
        )

        # Unvalidate via HTML card modal form (card=1 + X-Requested-With) returns updated fact_card HTML
        card_unval = self.client.post(
            url + "?edit=1",
            {"action": "unvalidate", "card": "1"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(card_unval.status_code, 200)
        html = card_unval.content.decode("utf-8")
        self.assertIn('data-testid="fact-card"', html)
        self.assertIn("Validation removed.", html)
        self.assertIn("data-kg-changed", html)
        self.assertIn('data-testid="fact-card-validate-btn"', html)
        self.assertIn('class="btn-secondary kg-validate-modal-btn" data-testid="fact-card-validate-btn"', html)
        self.assertNotIn('class="btn-primary" data-testid="fact-card-validate-btn"', html)
        self.assertNotIn('data-testid="fact-card-validated-pill"', html)
        self.assertEqual(
            KnowledgeEdit.objects.filter(
                fact_id="f1", kind=KnowledgeEdit.Kind.VALIDATE, status=KnowledgeEdit.Status.UNDONE
            ).count(),
            1,
        )

        # Validate via plain HTML POST returns fact_card HTML with Validated pill + green Undo button
        card_val = self.client.post(url + "?edit=1", {"action": "validate"})
        self.assertEqual(card_val.status_code, 200)
        val_html = card_val.content.decode("utf-8")
        self.assertIn("Validated.", val_html)
        self.assertIn('data-testid="fact-card-validated-pill"', val_html)
        self.assertIn('data-testid="fact-card-unvalidate-btn"', val_html)
        self.assertIn(
            'class="btn-secondary kg-validate-modal-btn kg-validate-modal-btn--active" data-testid="fact-card-unvalidate-btn"',
            val_html,
        )
        self.assertIn("Validated (Undo)", val_html)

    def test_slash_fact_id_can_be_validated_and_unvalidated(self):
        slash_id = "dna:genus:Testus:marker:mRNA/EST"
        KnowledgeFact.objects.create(
            fact_id=slash_id,
            subject="genus:Testus",
            section=KnowledgeFact.Section.DNA,
            predicate="has_sequences",
            label="mRNA/EST",
            statement="Testus has mRNA/EST sequences",
            works=1,
            in_release=True,
        )
        url = reverse("fact_validate", args=[slash_id])
        self.assertEqual(url, f"/taxonomy/fact/{slash_id}/validate/")

        self.client.force_login(self.editor)
        res = self.client.post(
            url, {"action": "validate"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest", HTTP_ACCEPT="application/json"
        )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["validated"])

        res_undo = self.client.post(
            url, {"action": "unvalidate"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest", HTTP_ACCEPT="application/json"
        )
        self.assertEqual(res_undo.status_code, 200)
        self.assertFalse(res_undo.json()["validated"])

    def test_put_on_badge_rendering_cache_zero_n_plus_one_and_release_survival(self):
        fact = KnowledgeFact.objects.get(pk="f1")
        edits.validate_fact(fact, self.email_editor)

        # Read-only Taxonomy Browser panel (cached via taxonomy_cache) shows green Validated badge,
        # masks email-format username, and NEVER shows inline Validate toggle buttons
        self.client.force_login(self.user)
        ro_panel = self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1"}).content.decode("utf-8")
        self.assertIn('data-testid="fact-validated-badge"', ro_panel)
        self.assertIn("kg-validated-badge", ro_panel)
        self.assertIn("Validated by curator", ro_panel)
        self.assertNotIn("curator@…", ro_panel)
        self.assertNotIn("curator@example.org", ro_panel)
        self.assertNotIn('data-testid="fact-validate-btn"', ro_panel)
        self.assertNotIn("data-fact-validate=", ro_panel)

        # Cached read-only species panel serves the Validated badge cleanly on second hit too
        ro_panel_cached = self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1"}).content.decode("utf-8")
        self.assertIn('data-testid="fact-validated-badge"', ro_panel_cached)

        # Read-only Fact Card shows the green Validated status pill without editor action bar
        ro_card = self.client.get(reverse("fact_card", args=["f1"])).content.decode("utf-8")
        self.assertIn('data-testid="fact-card-validated-pill"', ro_card)
        self.assertIn("Validated by curator", ro_card)
        self.assertNotIn("curator@…", ro_card)
        self.assertNotIn("curator@example.org", ro_card)
        self.assertNotIn('data-testid="fact-validate-bar"', ro_card)

        # Taxonomy Edit panel for hosts-only editor shows inline Validate toggle ONLY on hosts facts
        self.client.force_login(self.hosts_editor)
        edit_panel = self.client.get(
            reverse("species_page", args=["T-1"]), {"panel": "1", "edit": "1"}
        ).content.decode("utf-8")
        self.assertIn('data-fact-validate="f1"', edit_panel)
        self.assertIn('data-validated="1"', edit_panel)
        self.assertNotIn('data-fact-validate="f4"', edit_panel)  # f4 is places

        # put_on fetches decided_by in the single edit query (0 extra queries when reading decided_by.username)
        all_t1 = list(KnowledgeFact.objects.filter(subject="species:T-1", in_release=True))
        with CaptureQueriesContext(connection) as queries:
            loaded = edits.put_on(all_t1, subject="species:T-1")
            names = [f.validated.decided_by.username for f in loaded if f.validated]
        self.assertEqual(len(queries), 1)
        self.assertEqual(names, ["curator@example.org"])

        # Survives loading a new KG release that keeps f1 (in_release=True)
        self.load(small_release(), version="v2.0-synth")
        after = edits.put_on([KnowledgeFact.objects.get(pk="f1")], fact="f1")[0]
        self.assertIsNotNone(after.validated)
        self.assertTrue(after.is_validated)
        self.assertEqual(after.validated_by_name, "curator")

    def test_validating_supersedes_prior_flags_and_undo_restores_them(self):
        # Flag f1 BEFORE validation
        old_vote = KnowledgeVote.objects.create(
            fact_id="f1", user=self.flagger, agrees=False, reason=KnowledgeVote.Reason.DOUBTFUL
        )
        earlier = timezone.now() - timedelta(minutes=5)
        KnowledgeVote.objects.filter(pk=old_vote.pk).update(updated_at=earlier)

        self.assertEqual([f.pk for f in edits.questioned()], ["f1"])
        self.assertEqual(knowledge.flagged_subjects(), {"species:T-1"})

        # Editor validates f1 -> prior flag is superseded in questioned(), flagged_subjects(), and fact_card
        edits.validate_fact(KnowledgeFact.objects.get(pk="f1"), self.editor)
        self.assertEqual(list(edits.questioned()), [])
        self.assertEqual(knowledge.flagged_subjects(), set())

        self.client.force_login(self.editor)
        card_html = self.client.get(reverse("fact_card", args=["f1"]), {"edit": "1"}).content.decode("utf-8")
        self.assertIn("1 flag from before the validation is not counted", card_html)
        self.assertIn("Validation", card_html)
        self.assertNotIn("kg-diff", card_html)  # no spurious field diffs on Validation

        # Undoing validation resurfaces the prior flag
        edits.unvalidate_fact(KnowledgeFact.objects.get(pk="f1"), self.editor)
        self.assertEqual([f.pk for f in edits.questioned()], ["f1"])
        self.assertEqual(knowledge.flagged_subjects(), {"species:T-1"})

    def test_validating_trait_fact_boosts_key_confidence_and_exports_cleanly(self):
        # f6 is a morphology trait on species:T-1; add a contrasting synthetic state on species:T-2 so the key matrix includes this character
        KnowledgeFact.objects.filter(pk="f6").update(level="low")
        f6 = KnowledgeFact.objects.get(pk="f6")
        KnowledgeFact.objects.create(
            fact_id="f6-t2",
            subject="species:T-2",
            section=KnowledgeFact.Section.TRAITS,
            predicate="has_character_state",
            target=f6.target,
            label="smooth",
            group=f6.group,
            region=f6.region,
            aspect=f6.aspect,
            level="low",
            works=1,
            in_release=True,
        )
        knowledge_key_builder.clear_local_cache()
        cache.clear()
        m_before = knowledge_key_builder.build_scope_matrix("genus:Testus")
        char_before = next(c for c in m_before.characters if "armature" in c.char_id)
        self.assertEqual(char_before.high_count, 0)
        self.assertEqual(char_before.low_count, 2)

        edits.validate_fact(f6, self.editor)
        m_after = knowledge_key_builder.build_scope_matrix("genus:Testus")
        char_after = next(c for c in m_after.characters if "armature" in c.char_id)
        self.assertEqual(char_after.high_count, 1)
        self.assertEqual(char_after.low_count, 1)

        # CSV exports (species_csv + changes_csv) represent validation cleanly without spurious new_* diffs
        self.client.force_login(self.editor)
        sp_csv = b"".join(self.client.get(reverse("species_csv", args=["T-1"])).streaming_content).decode("utf-8")
        self.assertIn(",validated,", sp_csv)
        ch_csv = b"".join(self.client.get(reverse("changes_csv")).streaming_content).decode("utf-8")
        self.assertIn(",Validation,Accepted,f6,", ch_csv)


@override_settings(FACTS_IN_BACKGROUND=False)
class FactValidationFactCheckIntegrationTests(ReadingCase):
    def setUp(self):
        super().setUp()
        taxonomy_cache.clear_local_cache()

    def test_validating_fact_in_taxonomy_edit_rescores_fact_check_awards_bonus_and_populates_check_pool(self):
        # 1. Anna answers an unsettled REAL Fact Check question on h2 (Schedl, level=medium)
        row = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        self.assertEqual((row.kind, row.settled, row.right, row.points, row.points_first), ("real", "", None, WORK, WORK))
        self.assertEqual(FactGameReader.objects.get(pk=self.anna.pk).points, WORK)
        self.assertEqual(PlayerScore.objects.get(player=self.anna).score, WORK)

        # 2. Editor validates h2 via POST /taxonomy/fact/h2/validate/ (executing on_commit callbacks!)
        self.client.force_login(self.editor)
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(
                reverse("fact_validate", args=["h2"]),
                {"action": "validate"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["validated"])

        # 3. Anna's prior answer is immediately rescored as Settled.EDITOR with retroactive bonus points
        row.refresh_from_db()
        self.assertEqual(row.settled, FactGameAnswer.Settled.EDITOR)
        self.assertIs(row.right, True)
        self.assertEqual(row.points_first, WORK)
        self.assertEqual(row.points, WORK + BONUS)
        self.assertGreater(row.points, row.points_first)
        self.assertEqual(row.why, FactGameAnswer.Why.UPDATED)
        self.assertEqual(FactGameReader.objects.get(pk=self.anna.pk).points, WORK + BONUS)
        self.assertEqual(PlayerScore.objects.get(player=self.anna).score, WORK + BONUS)

        # 4. Ben requesting a KNOWN check gets h2 as a validated check (kind="settled") via _from_settled()
        with draws(KNOWN):
            check_row = fact_game.next_question(self.ben, "hosts")
        self.assertIsNotNone(check_row)
        self.assertEqual((check_row.kind, check_row.fact_id), ("settled", "h2"))

        # And h2 is never handed out as an open REAL question while validated
        FactGameAnswer.objects.filter(player=self.ben, choice="").delete()
        with draws(REAL):
            open_ids = set()
            for _ in range(10):
                q = fact_game.next_question(self.carla, "hosts")
                if q is None:
                    break
                open_ids.add(q.fact_id)
                cand = q.shown.get("candidate_index")
                fact_game.answer(self.carla, q.pk, f"opt:{cand}" if cand is not None else "none")
        self.assertNotIn("h2", open_ids)

        # 5. Undoing validation reverts Anna's answer back to open (unvalidated) and removes the bonus
        with self.captureOnCommitCallbacks(execute=True):
            res_undo = self.client.post(
                reverse("fact_validate", args=["h2"]),
                {"action": "unvalidate"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(res_undo.status_code, 200)
        self.assertFalse(res_undo.json()["validated"])

        row.refresh_from_db()
        self.assertEqual(row.settled, "")
        self.assertIsNone(row.right)
        self.assertEqual(row.points, WORK)
        self.assertEqual(FactGameReader.objects.get(pk=self.anna.pk).points, WORK)
        self.assertEqual(PlayerScore.objects.get(player=self.anna).score, WORK)


class ValidatedTerminologyTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        for idx in range(2):
            u = User.objects.create_user(f"term_proven_{idx}", password="pw")
            FactGameReader.objects.create(player=u, proven=True)
            FactGameAnswer.objects.create(
                player=u,
                question=f"q:term:{idx}",
                fact_id="f1",
                subject="species:T-1",
                section="hosts",
                predicate="has_host",
                source_id="src1",
                choice=FactGameAnswer.Choice.YES,
            )

    def test_community_signal_says_confirmed_not_verified_and_fact_game_uses_validated_copy(self):
        self.client.force_login(self.user)
        panel = self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1"}).content.decode("utf-8")
        plain = " ".join(strip_tags(panel).split())
        self.assertIn("✓ 2 confirmed", plain)
        self.assertNotIn("✓ 2 verified", plain)

        # Human-readable labels on FactGameAnswer use "validated" terminology
        self.assertEqual(FactGameAnswer.Settled.EDITOR.label, "Validated by an editor")
        self.assertEqual(FactGameAnswer.Kind.SETTLED.label, "A validated fact: a check")
        self.assertIn("validated", FactGameAnswer.Kind.REAL.label)
        self.assertIn("validated", FactGameAnswer.Why.UPDATED.label)

        # Templates use validated phrasing and contain zero prose dashes
        tpl_root = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"
        for rel in (
            "fact_game.html",
            "includes/fact_game_how.html",
            "includes/fact_game_result.html",
            "includes/fact_game_reading.html",
            "includes/fact_game_signal.html",
            "includes/fact_mark.html",
            "includes/fact_validate_button.html",
            "includes/fact_card.html",
        ):
            src = (tpl_root / rel).read_text(encoding="utf-8")
            self.assertNotIn("\u2014", src, f"{rel} must not contain em-dashes")
            self.assertNotIn("&mdash;", src, f"{rel} must not contain &mdash;")
            self.assertNotIn(" - ", src, f"{rel} must not contain spaced hyphens")
