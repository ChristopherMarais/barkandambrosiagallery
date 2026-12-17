"""
Comprehensive tests for PR-T1 (Taxonomy Edit tab, Flagged filter, granular per-category permissions,
Fact Check proven-reader signals, and direct primary source links):
  1. Strictly read-only Taxonomy browser (/taxonomy/) vs dedicated Edit tab (/taxonomy/edit/)
  2. Flagged facts visible on both browsers + Flagged filter toggle + search_all(flagged_only=True)
  3. Granular per-category KG fact permissions (7 sections + umbrella FACTS inclusion + server-side 403)
  4. Proven-reader Fact Check game indicators (confirmed, contested, unchecked, breakdown)
  5. Direct primary source links (↗) with valid non-nested HTML, safe URL sanitization, and 1 bulk query

Uses tiny synthetic fixtures only (never real knowledge-graph data).
"""
from html.parser import HTMLParser
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import strip_tags

from beetlesgallery.beetles_app import areas, knowledge, knowledge_people as people
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    FactGameAnswer,
    FactGameReader,
    KnowledgeEdit,
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeOpenGroup,
    KnowledgeSource,
    KnowledgeVote,
)
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, small_release
from beetlesgallery.beetles_app.test_knowledge_edits import NEW

User = get_user_model()


class LinkNestingParser(HTMLParser):
    """HTMLParser that inspects <a> elements and checks whether any <a> is nested inside a <button>."""

    def __init__(self):
        super().__init__()
        self.button_depth = 0
        self.nested_links = []
        self.src_links = []
        self.all_hrefs = []
        self._in_src_link = False
        self._current_src_link = None

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if tag == "button":
            self.button_depth += 1
        elif tag == "a":
            href = attr_map.get("href", "")
            self.all_hrefs.append(href)
            if self.button_depth > 0:
                self.nested_links.append(attr_map)
            classes = (attr_map.get("class") or "").split()
            if "kg-src-link" in classes:
                self._in_src_link = True
                self._current_src_link = {
                    "href": href,
                    "target": attr_map.get("target", ""),
                    "rel": attr_map.get("rel", ""),
                    "aria_label": attr_map.get("aria-label", ""),
                    "text": "",
                }

    def handle_endtag(self, tag):
        if tag == "button":
            self.button_depth = max(0, self.button_depth - 1)
        elif tag == "a" and self._in_src_link:
            self.src_links.append(self._current_src_link)
            self._in_src_link = False
            self._current_src_link = None

    def handle_data(self, data):
        if self._in_src_link and self._current_src_link is not None:
            self._current_src_link["text"] += data


def _grant(user, *area_keys, allowed=True):
    for key in area_keys:
        AreaGrant.objects.update_or_create(user=user, area=key, defaults={"allowed": allowed})
    for attr in ("_granted_areas", "_removed_areas", "_switch_levels"):
        user.__dict__.pop(attr, None)


class ReadOnlyBrowserAndEditTabTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        self.facts_editor = User.objects.create_user("t1_facts_editor", password="pw")
        _grant(self.facts_editor, areas.FACTS)
        self.hosts_editor = User.objects.create_user("t1_hosts_editor", password="pw")
        _grant(self.hosts_editor, areas.FACTS_HOSTS)
        self.species_editor = User.objects.create_user("t1_species_editor", password="pw")
        _grant(self.species_editor, areas.SPECIES)
        self.browser_url = reverse("taxonomy_browser")
        self.edit_url = reverse("taxonomy_edit")

    def test_taxonomy_browser_is_strictly_read_only_for_all_roles_even_with_edit_param(self):
        for actor in (self.user, self.hosts_editor, self.facts_editor, self.superuser):
            self.client.force_login(actor)
            for query in ({}, {"edit": "1"}):
                with self.subTest(actor=actor.username, query=query):
                    res = self.client.get(self.browser_url, query)
                    self.assertEqual(res.status_code, 200)
                    html = res.content.decode()
                    self.assertNotIn("data-kg-edit", html)
                    self.assertNotIn('id="taxonomy-edit-toggle"', html)
                    self.assertNotIn('id="mobile-taxonomy-edit-toggle"', html)
                    self.assertNotIn('id="taxonomy-edit-banner"', html)
                    self.assertNotIn('data-testid="edit-taxon"', html)
                    self.assertIn("const EDIT_MODE = false;", html)

        # Group & species panels in read-only browser never render inline "Edit facts" or "Knowledge graph <ver>" footer
        self.client.force_login(self.facts_editor)
        panel_html = self.client.get(
            reverse("group_page", args=["genus", "Testus"]), {"panel": "1"}
        ).content.decode()
        self.assertNotIn('data-testid="edit-taxon"', panel_html)
        self.assertNotIn("Edit facts", panel_html)
        self.assertNotIn("Knowledge graph", panel_html)

        species_panel = self.client.get(
            reverse("species_page", args=["T-1"]), {"panel": "1"}
        ).content.decode()
        self.assertNotIn("Knowledge graph", species_panel)

    def test_taxonomy_edit_tab_access_and_persistent_edit_mode(self):
        # Anonymous -> redirect to login
        self.client.logout()
        self.assertRedirectsToLogin(self.client.get(self.edit_url))

        # Basic logged-in user -> 403 needs_access.html
        self.client.force_login(self.user)
        denied = self.client.get(self.edit_url)
        self.assertContains(denied, 'data-testid="needs-access"', status_code=403)

        # Every permitted role gets 200 with persistent editing mode banner and no exit toggle
        for actor, expects_fact_edit in (
            (self.facts_editor, True),
            (self.hosts_editor, True),
            (self.species_editor, False),
            (self.superuser, True),
        ):
            with self.subTest(actor=actor.username):
                self.client.force_login(actor)
                res = self.client.get(self.edit_url)
                self.assertEqual(res.status_code, 200)
                html = res.content.decode()
                self.assertIn('<section id="taxonomy-browser-root" class="relative z-0" data-kg-edit>', html)
                self.assertIn('data-testid="taxonomy-edit-banner"', html)
                self.assertIn(">Editing mode</span>", html)
                self.assertNotIn("changes apply to taxonomy facts", html)
                self.assertNotIn("Flagged &amp; updates queue", html)
                self.assertIn('data-testid="taxonomy-lock-status"', html)
                self.assertNotIn("Select a taxon to lock", html)
                if expects_fact_edit:
                    self.assertIn('id="taxonomy-lock-status" data-testid="taxonomy-lock-status" class="kg-lock-pill" hidden>', html)
                self.assertIn('data-testid="mobile-edit-indicator"', html)
                self.assertNotIn('id="taxonomy-edit-toggle"', html)
                self.assertNotIn('id="mobile-taxonomy-edit-toggle"', html)
                self.assertNotIn('id="taxonomy-exit-edit"', html)
                self.assertIn('data-testid="tab-taxonomy-edit">Edit</a>', html)
                self.assertIn(f"const CAN_EDIT_FACTS = {'true' if expects_fact_edit else 'false'};", html)

    def test_species_only_editor_sees_edit_tab_but_cannot_mutate_facts_or_locks(self):
        self.client.force_login(self.species_editor)
        browser_html = self.client.get(self.browser_url).content.decode()
        self.assertIn('data-testid="tab-taxonomy-edit">Edit</a>', browser_html)
        self.assertEqual(self.client.post(reverse("taxon_edit_lock"), {"subject": "species:T-1"}).status_code, 403)
        self.assertEqual(
            self.client.post(reverse("fact_edit", args=["f1"]), {"kind": "remove", "note": "No"}).status_code, 403
        )
        self.assertEqual(self.client.get(reverse("fact_add"), {"taxon": "species:T-1"}).status_code, 403)


class FlaggedVisibilityAndFilterTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        self.editor = User.objects.create_user("t1_flag_editor", password="pw")
        _grant(self.editor, areas.FACTS)
        self.other = User.objects.create_user("t1_flagger", password="pw")

    def test_flagged_badge_visible_to_all_users_without_leaking_agree_or_flagger_details(self):
        KnowledgeVote.objects.create(fact_id="f1", user=self.other, agrees=False, reason="doubtful")
        KnowledgeVote.objects.create(fact_id="f1", user=self.editor, agrees=True)

        # Basic user sees Flagged badge on read-only panel, NO agree count, NO flagger identity
        self.client.force_login(self.user)
        sp_read = self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1"}).content.decode()
        self.assertIn("kg-flagged-badge", sp_read)
        self.assertIn("Flagged", sp_read)
        self.assertNotIn("t1_flagger", sp_read)
        self.assertNotIn("✓ Agree", sp_read)

        # Editor sees Flagged badge on Edit panel as well
        self.client.force_login(self.editor)
        sp_edit = self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1", "edit": "1"}).content.decode()
        self.assertIn("kg-flagged-badge", sp_edit)

    def test_flagged_subjects_single_query_and_respects_removals_and_corrections(self):
        KnowledgeVote.objects.create(fact_id="f1", user=self.other, agrees=False, reason="doubtful")
        KnowledgeVote.objects.create(fact_id="s1", user=self.other, agrees=False, reason="not_in_source")
        # Agree-only vote does NOT flag a subject
        KnowledgeVote.objects.create(fact_id="f4", user=self.user, agrees=True)

        with CaptureQueriesContext(connection) as queries:
            subjects = knowledge.flagged_subjects()
        self.assertEqual(len(queries), 1)
        self.assertEqual(subjects, {"species:T-1", "species:T-2"})

        # Removing s1 excludes species:T-2 from flagged_subjects
        KnowledgeEdit.objects.create(
            kind=KnowledgeEdit.Kind.REMOVE,
            status=KnowledgeEdit.Status.ACCEPTED,
            fact_id="s1",
            subject="species:T-2",
            name="Testus duo",
            predicate="has_host",
            user=self.editor,
            decided_by=self.editor,
        )
        self.assertEqual(knowledge.flagged_subjects(), {"species:T-1"})

        # Correcting f1 clears votes created before the correction
        from django.utils import timezone
        KnowledgeEdit.objects.create(
            kind=KnowledgeEdit.Kind.CORRECT,
            status=KnowledgeEdit.Status.ACCEPTED,
            fact_id="f1",
            subject="species:T-1",
            name="Testus unus",
            predicate="has_host",
            before={"label": "Pinus radiata"},
            after={"label": "Abies alba"},
            user=self.editor,
            decided_by=self.editor,
            decided_at=timezone.now(),
        )
        self.assertEqual(knowledge.flagged_subjects(), set())

    def test_flagged_filter_toggle_context_and_search_all_flagged_only(self):
        KnowledgeVote.objects.create(fact_id="f1", user=self.other, agrees=False, reason="doubtful")

        # Normal read-only Taxonomy browser omits the Filters menu; Edit taxonomy shows it inside an Annotate-style collapsible menu
        self.client.force_login(self.user)
        browser_res = self.client.get(reverse("taxonomy_browser"))
        self.assertEqual(browser_res.status_code, 200)
        browser_html = browser_res.content.decode()
        self.assertNotIn('data-testid="taxonomy-filters-menu"', browser_html)
        self.assertNotIn('data-testid="taxonomy-flagged-filter"', browser_html)

        self.client.force_login(self.editor)
        edit_res = self.client.get(reverse("taxonomy_edit"))
        self.assertEqual(edit_res.status_code, 200)
        edit_html = edit_res.content.decode()
        self.assertIn('data-testid="taxonomy-filters-menu"', edit_html)
        self.assertIn('data-testid="taxonomy-flagged-filter"', edit_html)
        self.assertIn('data-testid="taxonomy-apply-filters"', edit_html)
        self.assertIn("Flagged for review", " ".join(strip_tags(edit_html).split()))

        overview_edit = self.client.get(reverse("taxonomy_overview"), {"edit": "1"}).json()
        self.assertEqual(overview_edit["flagged_count"], 1)
        tree_edit = self.client.get(reverse("taxonomy_tree_data"), {"edit": "1"}).json()
        self.assertEqual(tree_edit["flagged_subjects"], ["species:T-1"])

        # Normal search for "Testus" returns both T-1 and T-2; flagged=1 returns ONLY T-1
        self.client.force_login(self.user)
        all_res = self.client.get(reverse("taxonomy_search_all"), {"q": "Testus"}).json()["results"]
        all_sp = {r["species_id"] for r in all_res if r["rank"] == "species"}
        self.assertEqual(all_sp, {"T-1", "T-2"})

        flagged_res = self.client.get(
            reverse("taxonomy_search_all"), {"q": "Testus", "flagged": "1"}
        ).json()["results"]
        self.assertEqual([r["species_id"] for r in flagged_res], ["T-1"])

        # Searching for "Picea" (only on unflagged T-2) with flagged=1 returns empty
        self.assertEqual(
            self.client.get(reverse("taxonomy_search_all"), {"q": "Picea", "flagged": "1"}).json()["results"],
            [],
        )

        # Typing "flagged" in search box finds flagged taxa cleanly
        literal_res = self.client.get(reverse("taxonomy_search_all"), {"q": "flagged"}).json()["results"]
        self.assertEqual(len(literal_res), 1)
        self.assertEqual((literal_res[0]["species_id"], literal_res[0]["match_reason"]), ("T-1", "Flagged"))

        # Direct knowledge.search_all("", flagged_only=True) lists flagged taxa too
        empty_flagged = knowledge.search_all("", flagged_only=True)
        self.assertEqual([r["species_id"] for r in empty_flagged], ["T-1"])


class GranularSectionPermissionsTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        KnowledgeOpenGroup.objects.all().delete()
        self.hosts_only = User.objects.create_user("t1_hosts_only", password="pw")
        _grant(self.hosts_only, areas.FACTS_HOSTS)
        self.full_editor = User.objects.create_user("t1_full_editor", password="pw")
        _grant(self.full_editor, areas.FACTS)

    def test_umbrella_facts_includes_all_seven_sections_and_individual_removal_overrides(self):
        all_sections = set(KnowledgeFact.Section.values)
        self.assertEqual(people.editable_sections(self.full_editor), all_sections)
        for sec in all_sections:
            self.assertTrue(people.can_edit_section(self.full_editor, sec))
            self.assertTrue(areas.has_area(self.full_editor, people.SECTION_AREAS[sec]))

        # Explicitly taking away FACTS_PLACES overrides umbrella FACTS for places only
        _grant(self.full_editor, areas.FACTS_PLACES, allowed=False)
        self.assertFalse(people.can_edit_section(self.full_editor, KnowledgeFact.Section.PLACES))
        self.assertTrue(people.can_edit_section(self.full_editor, KnowledgeFact.Section.HOSTS))

        # Section-only user only has hosts
        self.assertEqual(people.editable_sections(self.hosts_only), {KnowledgeFact.Section.HOSTS})
        self.assertTrue(people.can_edit_any_facts(self.hosts_only))
        self.assertFalse(people.can_edit_any_facts(self.user))

    def test_section_scoped_ui_controls_and_server_side_enforcement(self):
        self.client.force_login(self.hosts_only)

        # Panel in edit mode shows + Add ONLY on hosts, NOT on places/size/traits
        panel = self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1", "edit": "1"}).content.decode()
        self.assertIn("predicate=has_host", panel)
        self.assertNotIn("predicate=occurs_in", panel)
        self.assertNotIn("predicate=has_measurement", panel)
        self.assertNotIn("predicate=has_character_state", panel)
        self.assertIn('data-testid="add-fact"', panel)

        # Fact card shows edit form for hosts (f1), hides it for places (f4)
        hosts_card = self.client.get(reverse("fact_card", args=["f1"]), {"edit": "1"}).content.decode()
        self.assertIn('data-testid="edit-fact"', hosts_card)
        places_card = self.client.get(reverse("fact_card", args=["f4"]), {"edit": "1"}).content.decode()
        self.assertNotIn('data-testid="edit-fact"', places_card)

        # fact_add step 1 lists ONLY host predicates
        add_menu = self.client.get(reverse("fact_add"), {"taxon": "species:T-1"}).content.decode()
        self.assertIn("predicate=has_host", add_menu)
        self.assertIn("predicate=not_a_host", add_menu)
        self.assertNotIn("predicate=occurs_in", add_menu)
        self.assertNotIn("predicate=has_measurement", add_menu)

        # Lock acquire/unlock works for section editors too
        self.assertEqual(self.client.post(reverse("taxon_edit_lock"), {"subject": "species:T-1"}).status_code, 200)

        # Server-side 403 when hosts-only user POSTs edit to a places fact (f4) or adds a places fact
        denied_edit = self.client.post(
            reverse("fact_edit", args=["f4"]) + "?edit=1",
            {"kind": "remove", "note": "Should be forbidden"},
        )
        self.assertEqual(denied_edit.status_code, 403)
        self.assertContains(denied_edit, "Edit distribution", status_code=403)
        self.assertFalse(KnowledgeEdit.objects.exists())

        denied_add_get = self.client.get(
            reverse("fact_add"), {"taxon": "species:T-1", "predicate": "occurs_in"}
        )
        self.assertEqual(denied_add_get.status_code, 403)

        denied_add_post = self.client.post(
            reverse("fact_add"),
            {"taxon": "species:T-1", "predicate": "occurs_in", "label": "Mexico", **NEW},
        )
        self.assertEqual(denied_add_post.status_code, 403)
        self.assertFalse(KnowledgeEdit.objects.exists())

        # Editing and adding within hosts succeeds immediately even in a closed group
        ok_edit = self.client.post(
            reverse("fact_edit", args=["f1"]) + "?edit=1",
            {"kind": "correct", "label": "Picea abies", "note": "Verified in source"},
        )
        self.assertEqual(ok_edit.status_code, 200)
        self.assertContains(ok_edit, "Saved.")
        self.assertEqual(KnowledgeEdit.objects.filter(status=KnowledgeEdit.Status.ACCEPTED).count(), 1)

        ok_add = self.client.post(
            reverse("fact_add") + "?edit=1",
            {"taxon": "species:T-1", "predicate": "has_host", "label": "Abies alba", **NEW},
        )
        self.assertEqual(ok_add.status_code, 200)
        self.assertContains(ok_add, "Added.")
        self.assertEqual(KnowledgeEdit.objects.filter(status=KnowledgeEdit.Status.ACCEPTED).count(), 2)

        self.assertEqual(self.client.post(reverse("taxon_edit_unlock"), {"subject": "species:T-1"}).status_code, 200)


class CheckTheSourceGameSignalsTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        self.proven_readers = []
        for idx in range(5):
            u = User.objects.create_user(f"proven_{idx}", password="pw")
            FactGameReader.objects.create(player=u, proven=True)
            self.proven_readers.append(u)
        self.unproven = User.objects.create_user("unproven_reader", password="pw")
        FactGameReader.objects.create(player=self.unproven, proven=False)
        self.no_reader = User.objects.create_user("no_reader_row", password="pw")

    def _answer(self, player, fact_id, choice, q_suffix=""):
        return FactGameAnswer.objects.create(
            player=player,
            question=f"q:{fact_id}:{player.pk}:{q_suffix}",
            fact_id=fact_id,
            subject="species:T-1",
            section="hosts",
            predicate="has_host",
            source_id="src1",
            choice=choice,
        )

    def test_game_signals_status_rules_filtering_and_single_query(self):
        # f1: confirmed (2 proven yes; unproven no + skip + no_access ignored)
        self._answer(self.proven_readers[0], "f1", FactGameAnswer.Choice.YES)
        self._answer(self.proven_readers[1], "f1", FactGameAnswer.Choice.YES)
        self._answer(self.proven_readers[2], "f1", FactGameAnswer.Choice.SKIP)
        self._answer(self.proven_readers[3], "f1", FactGameAnswer.Choice.NO_ACCESS)
        self._answer(self.unproven, "f1", FactGameAnswer.Choice.NO)
        self._answer(self.no_reader, "f1", FactGameAnswer.Choice.ABSENT)

        # f4: contested (3 proven yes, 1 proven no, 1 proven absent -> disagree=2 >= 2)
        self._answer(self.proven_readers[0], "f4", FactGameAnswer.Choice.YES)
        self._answer(self.proven_readers[1], "f4", FactGameAnswer.Choice.YES)
        self._answer(self.proven_readers[2], "f4", FactGameAnswer.Choice.YES)
        self._answer(self.proven_readers[3], "f4", FactGameAnswer.Choice.NO)
        self._answer(self.proven_readers[4], "f4", FactGameAnswer.Choice.ABSENT)

        # f5: unchecked (only unproven reader answered)
        self._answer(self.unproven, "f5", FactGameAnswer.Choice.YES)

        # f6: contested (1 yes, 1 absent -> disagree >= yes)
        self._answer(self.proven_readers[0], "f6", FactGameAnswer.Choice.YES)
        self._answer(self.proven_readers[1], "f6", FactGameAnswer.Choice.ABSENT)

        with CaptureQueriesContext(connection) as queries:
            signals = knowledge.game_signals(["f1", "f4", "f5", "f6", "f7"])
        self.assertEqual(len(queries), 1)

        self.assertEqual(signals["f1"]["status"], "confirmed")
        self.assertEqual((signals["f1"]["yes"], signals["f1"]["no"], signals["f1"]["absent"]), (2, 0, 0))
        self.assertEqual(signals["f4"]["status"], "contested")
        self.assertEqual((signals["f4"]["yes"], signals["f4"]["no"], signals["f4"]["absent"]), (3, 1, 1))
        self.assertEqual(signals["f6"]["status"], "contested")
        self.assertNotIn("f5", signals)
        self.assertNotIn("f7", signals)

        # Rendered badges in taxon_facts.html + breakdown in fact_card.html
        self.client.force_login(self.user)
        panel = self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1"}).content.decode()
        self.assertIn('data-testid="game-signal-confirmed"', panel)
        self.assertIn("✓ 2", " ".join(strip_tags(panel).split()))
        self.assertIn('data-testid="game-signal-contested"', panel)
        self.assertIn("⚠ contested", panel)

        card_f4 = self.client.get(reverse("fact_card", args=["f4"])).content.decode()
        self.assertIn('data-testid="fact-game-breakdown"', card_f4)
        self.assertIn("Fact Check (proven readers): 3 confirmed", card_f4)
        self.assertIn("1 not in source", card_f4)
        self.assertIn("1 says otherwise", card_f4)

        card_f5 = self.client.get(reverse("fact_card", args=["f5"])).content.decode()
        self.assertNotIn('data-testid="fact-game-breakdown"', card_f5)


class PrimarySourceLinksTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        # Create synthetic sources/evidence covering preference & sanitization rules
        self.src_second_hand = KnowledgeSource.objects.create(
            source_id="src-2nd",
            citation="Secondary Compendium (2022)",
            url="https://example.org/secondary",
            kind="paper",
        )
        self.src_primary_doi = KnowledgeSource.objects.create(
            source_id="src-doi-only",
            citation="Primary DOI Paper (2020)",
            doi="10.1234/synth.primary",
            url="",
            kind="paper",
        )
        self.src_bad_scheme = KnowledgeSource.objects.create(
            source_id="src-bad",
            citation="Bad Scheme Source (2021)",
            url="javascript:alert(1)",
            kind="website",
        )
        self.src_source_url = KnowledgeSource.objects.create(
            source_id="src-url-only",
            citation="Source URL Paper (2019)",
            url="https://example.org/from-source",
            kind="paper",
        )

    def test_primary_sources_bulk_query_precedence_and_url_sanitization(self):
        # Clear existing evidence on f1, f4, f5, f6 so we control every row cleanly
        KnowledgeEvidence.objects.filter(fact_id__in=["f1", "f4", "f5", "f6"]).delete()

        # f1: non-second-hand DOI fallback beats second-hand evidence URL; opposing evidence ignored
        KnowledgeEvidence.objects.create(
            fact_id="f1", source=self.src_second_hand, supports=True, second_hand=True,
            url="https://example.org/secondary-ev", year=2022,
        )
        KnowledgeEvidence.objects.create(
            fact_id="f1", source=self.src_primary_doi, supports=True, second_hand=False,
            url="", year=2020,
        )
        KnowledgeEvidence.objects.create(
            fact_id="f1", source=self.src_source_url, supports=False, second_hand=False,
            url="https://example.org/against", year=2023,
        )

        # f4: bad javascript: evidence URL is stripped and falls back to safe source.url
        KnowledgeEvidence.objects.create(
            fact_id="f4", source=self.src_source_url, supports=True, second_hand=False,
            url="javascript:alert(1)", year=2019,
        )

        # f5: ONLY unsafe javascript: URLs -> omitted cleanly
        KnowledgeEvidence.objects.create(
            fact_id="f5", source=self.src_bad_scheme, supports=True, second_hand=False,
            url="javascript:alert(2)", year=2021,
        )

        # f6: direct evidence.url wins over source.url
        KnowledgeEvidence.objects.create(
            fact_id="f6", source=self.src_source_url, supports=True, second_hand=False,
            url="https://example.org/direct-ev", year=2021,
        )

        with CaptureQueriesContext(connection) as queries:
            links = knowledge.primary_sources(["f1", "f4", "f5", "f6"])
        self.assertEqual(len(queries), 1)

        self.assertEqual(links["f1"][0], "https://doi.org/10.1234/synth.primary")
        self.assertEqual(links["f4"][0], "https://example.org/from-source")
        self.assertNotIn("f5", links)
        self.assertEqual(links["f6"][0], "https://example.org/direct-ev")

        # Rendered species panel uses valid non-nested sibling <a class="kg-src-link"> and never emits javascript:
        self.client.force_login(self.user)
        panel_html = self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1"}).content.decode()
        parser = LinkNestingParser()
        parser.feed(panel_html)

        self.assertEqual(parser.nested_links, [], "Primary source <a> must never be nested inside <button>")
        self.assertTrue(parser.src_links, "Expected primary source links to render on facts with safe URLs")
        hrefs = {item["href"] for item in parser.src_links}
        self.assertIn("https://doi.org/10.1234/synth.primary", hrefs)
        self.assertIn("https://example.org/from-source", hrefs)
        self.assertIn("https://example.org/direct-ev", hrefs)
        for item in parser.src_links:
            self.assertEqual(item["target"], "_blank")
            self.assertEqual(item["rel"], "noopener")
            self.assertEqual(item["aria_label"], "Open primary source")
            self.assertTrue(item["href"].startswith(("https://", "http://")), item["href"])
        self.assertIn("fi-rr-arrow-up-right-from-square", panel_html)
        self.assertNotIn("↗", panel_html)
        self.assertFalse(any(h.lower().startswith("javascript:") for h in parser.all_hrefs))


class TaxonomyReadabilityAndFlagUXTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        self.client.force_login(self.user)

    def test_at_a_glance_renders_table_with_linked_sources_and_clear_counts(self):
        panel_html = self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1"}).content.decode()
        self.assertIn('data-testid="glance-table"', panel_html)
        self.assertIn('data-testid="fact-primary-source"', panel_html)
        self.assertIn("https://example.org/a", panel_html)
        self.assertIn("source", panel_html)
        self.assertNotIn(" work", panel_html)
        # Explicit section header units instead of mysterious bare counts
        self.assertIn("fact", panel_html)
        self.assertIn("place", panel_html)
        self.assertIn("trait", panel_html)
        # No nested <a> inside <button> anywhere in panel (including glance, conflicts, traits)
        parser = LinkNestingParser()
        parser.feed(panel_html)
        self.assertEqual(parser.nested_links, [])

    def test_shared_by_its_species_folds_into_normal_sections_and_popup_links_sources(self):
        from beetlesgallery.beetles_app.test_knowledge_shared import unanimous_release
        from beetlesgallery.beetles_app.testing import make_taxon

        for i in (3, 4):
            make_taxon(f"T-{i}", scientific_name=f"Testus no{i}", genus="Testus", species=f"no{i}", tribe="Testini", subfamily="Scolytinae")
        self.load(unanimous_release())

        genus_html = self.client.get(reverse("group_page", args=["genus", "Testus"]), {"panel": "1"}).content.decode()
        self.assertNotIn("Shared by its species", genus_html)
        self.assertNotIn('id="kg-shared"', genus_html)
        self.assertNotIn("Across species", genus_html)
        self.assertNotIn("across species", genus_html)
        self.assertNotIn("species with records", genus_html)
        self.assertIn('id="kg-hosts"', genus_html)
        self.assertIn('data-testid="shared-section-hosts"', genus_html)
        self.assertIn('id="kg-traits"', genus_html)
        self.assertIn('data-testid="shared-trait-pill"', genus_html)
        self.assertIn('data-testid="fact-source-count"', genus_html)
        self.assertIn('data-testid="fact-primary-source"', genus_html)

        # No nested <a> inside <button> anywhere on unanimous higher-taxon panel
        parser = LinkNestingParser()
        parser.feed(genus_html)
        self.assertEqual(parser.nested_links, [])

        sharing_html = self.client.get(
            reverse("group_shared", args=["genus", "Testus"]),
            {"kind": "hosts", "level": "family", "value": "Pinaceae"},
        ).content.decode()
        self.assertIn('data-dialog-title="Fact sources"', sharing_html)
        self.assertIn('data-testid="sharing-sources"', sharing_html)
        self.assertIn('data-testid="fact-primary-source"', sharing_html)
        self.assertIn('data-fact-flag="f1"', sharing_html)

    def test_direct_flag_button_and_flag_query_auto_expands_flag_form_and_links_doi_sources(self):
        panel_html = self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1"}).content.decode()
        self.assertIn('data-fact-flag="f1"', panel_html)

        # Default fact card keeps flag action clean without cluttered helper text
        card_default = self.client.get(reverse("fact_card", args=["f1"])).content.decode()
        self.assertIn("Flag this fact for review", card_default)
        self.assertIn("Why should reviewers check this fact?", card_default)
        self.assertNotIn("Spot an error or weak source?", card_default)
        self.assertNotIn("the page stays unchanged until reviewed", card_default)
        self.assertIn('aria-expanded="false"', card_default)

        # ?flag=1 auto-expands the flag form immediately
        card_flag = self.client.get(reverse("fact_card", args=["f1"]), {"flag": "1"}).content.decode()
        self.assertIn('aria-expanded="true"', card_flag)

        # DOI-only source without evidence.url still renders as a clickable DOI link inside fact_card
        doi_src = KnowledgeSource.objects.create(
            source_id="src-card-doi", citation="Card DOI Paper (2024)", doi="10.5555/card.test", url="", kind="paper"
        )
        KnowledgeEvidence.objects.create(fact_id="f1", source=doi_src, supports=True, url="")
        card_with_doi = self.client.get(reverse("fact_card", args=["f1"])).content.decode()
        self.assertIn("https://doi.org/10.5555/card.test", card_with_doi)

    def test_taxonomy_browser_has_how_it_works_button_and_omits_panel_bloat_text(self):
        browser_html = self.client.get(reverse("taxonomy_browser")).content.decode()
        self.assertIn('data-testid="taxonomy-info-btn"', browser_html)
        self.assertIn('aria-label="How it works"', browser_html)
        self.assertIn("fi-rr-info", browser_html)
        self.assertNotIn("<span>How it works</span>", browser_html)
        self.assertNotIn("kg-flag-svg", browser_html)
        self.assertNotIn('class="kg-collapsible-chevron" fill="none"', browser_html)
        self.assertIn('data-testid="taxonomy-info-dialog"', browser_html)
        self.assertIn("Flag a fact", browser_html)
        self.assertIn("genetic resources", browser_html)
        self.assertNotIn("DNA records", browser_html)
        self.assertIn("pathogens, parasites and predators, associated organisms", browser_html)
        self.assertNotIn("enemies &amp; other organisms", browser_html)
        # Taxonomy details starts closed like all other sub-menus (only At a glance opens by default)
        self.assertIn(
            'id="taxonomy-details-section" data-testid="taxonomy-details-collapsible">',
            browser_html,
        )
        self.assertNotIn(
            'data-testid="taxonomy-details-collapsible" open',
            browser_html,
        )
        self.assertNotIn(
            'data-testid="synonyms-collapsible" open',
            browser_html,
        )
        # Initial shell order places facts-section BEFORE taxonomy-details BEFORE synonyms so At a glance is always on top
        self.assertLess(
            browser_html.index('id="facts-section"'),
            browser_html.index('id="taxonomy-details-section"'),
        )
        self.assertLess(
            browser_html.index('id="taxonomy-details-section"'),
            browser_html.index('id="synonyms-section"'),
        )

        for panel_url in (
            reverse("group_page", args=["subfamily", "Scolytinae"]),
            reverse("group_page", args=["genus", "Testus"]),
            reverse("species_page", args=["T-1"]),
        ):
            panel_html = self.client.get(panel_url, {"panel": "1"}).content.decode()
            self.assertNotIn("What sources say about the", panel_html)
            self.assertNotIn("Collected from publications", panel_html)
            self.assertNotIn("Nothing recorded yet", panel_html)
            self.assertNotIn('data-testid="changes-link"', panel_html)
            self.assertNotIn('data-testid="facts-csv"', panel_html)
            self.assertNotIn('class="kg-jump"', panel_html)
            self.assertNotIn("DNA records", panel_html)
            self.assertIn("fi-rr-angle-small-down", panel_html)
            self.assertNotIn('class="kg-collapsible-chevron" fill="none"', panel_html)
            self.assertNotIn("M3 2.5v11", panel_html)
        species_panel = self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1"}).content.decode()
        self.assertIn("fi-rr-flag", species_panel)
        self.assertIn("Genetic resources", species_panel)

        # Taxonomy details and Described names / synonyms move below At a glance (or top of .kg when no glance)
        # and are rescued AFTER element (never before element) across reloads
        js = (Path(settings.BASE_DIR) / "beetlesgallery" / "static" / "js" / "taxon_facts.js").read_text(encoding="utf-8")
        self.assertIn('document.getElementById("taxonomy-details-section")', js)
        self.assertIn('document.getElementById("synonyms-section")', js)
        self.assertIn('element.insertAdjacentElement("afterend", taxDet)', js)
        self.assertNotIn("insertBefore(taxDet, element)", js)
        self.assertNotIn("insertBefore(syn, element)", js)
        self.assertIn('glance.insertAdjacentElement("afterend", rescued.taxDet)', js)
        self.assertIn('rescued.taxDet.insertAdjacentElement("afterend", rescued.syn)', js)
        self.assertIn('var kgRoot = element.querySelector(".kg")', js)
        self.assertIn("kgRoot.prepend(rescued.syn)", js)
        self.assertIn("kgRoot.prepend(rescued.taxDet)", js)

    def test_edit_mode_pen_icons_and_standardized_direct_edit_modal(self):
        # Read-only panel shows flag buttons and never edit pen buttons
        ro_panel = self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1"}).content.decode()
        self.assertIn('data-fact-flag="f1"', ro_panel)
        self.assertNotIn('data-fact-edit=', ro_panel)
        self.assertNotIn('data-testid="fact-edit-btn"', ro_panel)

        # Grant a user hosts-only edit permission and verify direct edit pen icons respect section permissions
        hosts_editor = User.objects.create_user("edit_pen_hosts", password="pw")
        _grant(hosts_editor, areas.FACTS_HOSTS)
        self.client.force_login(hosts_editor)

        edit_panel = self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1", "edit": "1"}).content.decode()
        self.assertIn('data-fact-edit="f1"', edit_panel)
        self.assertIn('data-testid="fact-edit-btn"', edit_panel)
        self.assertIn("fi-rr-edit", edit_panel)
        self.assertNotIn('data-fact-edit="f4"', edit_panel)  # f4 is places, not permitted for hosts-only editor
        self.assertNotIn("kg-flag-icon-btn", edit_panel)  # No flag-for-review buttons in Edit mode

        # Flag f1 by another user so we can confirm editors still see existing flags without the flag form
        KnowledgeVote.objects.create(fact_id="f1", user=self.user, agrees=False, reason="wrong_source")

        # Edit-mode fact card: no "Flag this fact for review" form, no nested <details>/<summary>Edit</summary>, form immediately shown
        edit_card = self.client.get(reverse("fact_card", args=["f1"]), {"edit": "1"}).content.decode()
        self.assertIn('data-dialog-title="Edit fact"', edit_card)
        self.assertIn('data-dialog-icon="fi-rr-edit"', edit_card)
        self.assertIn('data-testid="edit-fact"', edit_card)
        self.assertIn('<div class="kg-edit" data-testid="edit-fact">', edit_card)
        self.assertNotIn('<details class="kg-edit"', edit_card)
        self.assertNotIn("<summary>Edit</summary>", edit_card)
        self.assertIn('data-testid="edit-fact-tabs"', edit_card)
        self.assertIn('data-testid="supporting-source-details"', edit_card)
        self.assertNotIn('data-testid="flag-review"', edit_card)
        self.assertNotIn('data-testid="flag-fact-btn"', edit_card)
        self.assertIn('data-testid="said"', edit_card)  # Editors still see why users flagged the fact

        # Read-only fact card keeps "Flag this fact for review" and omits the edit form
        ro_card = self.client.get(reverse("fact_card", args=["f1"])).content.decode()
        self.assertIn('data-dialog-title="Fact details"', ro_card)
        self.assertIn('data-testid="flag-review"', ro_card)
        self.assertNotIn('data-testid="edit-fact"', ro_card)

        # Standardized dialog chrome without Previous/Next modal pager in taxon_facts.js
        js = (Path(settings.BASE_DIR) / "beetlesgallery" / "static" / "js" / "taxon_facts.js").read_text(encoding="utf-8")
        self.assertIn('class="kg-dialog-head"', js)
        self.assertIn('class="kg-dialog-foot"', js)
        self.assertIn("data-kg-close", js)
        self.assertIn("[data-fact-edit]", js)
        self.assertNotIn("kg-nav", js)
        self.assertNotIn("data-kg-step", js)
        self.assertNotIn("Previous", js)



