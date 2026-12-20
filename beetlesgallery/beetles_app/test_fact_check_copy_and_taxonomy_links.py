"""
Tests for Fact Check copy cleanup and site-wide legacy species page redirection to the Taxonomy Browser:
1. Fact Check scope reminder says "source" instead of "paper" across question cards, info modal, and How It Works.
2. Redundant verbose feedback ("You picked ... Our record has ... That costs nothing.") is removed from Fact Check results.
3. Fact Check results tell players they can flag the fact for review (not add it on a species page) and include a
   clean Taxonomy Browser link pointing directly to /taxonomy/?species=... (never /taxonomy/species/...).
4. Legacy /taxonomy/species/<id>/ redirects cleanly to /taxonomy/?species=<id> (or /taxonomy/edit/?species=<id>
   for authorized editors with ?edit=1), while ?panel=1 continues serving the Taxonomy Browser facts fragment.
5. Site-wide links in templates, JS, and Python helpers no longer link to /taxonomy/species/<id>/; zero prose dashes.
"""
from pathlib import Path
import re

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import (
    fact_game,
    game_session_review,
    knowledge,
    knowledge_edit_views,
    morph_game,
    taxon_links,
)
from beetlesgallery.beetles_app.models import AreaGrant, GamePreference, KnowledgeVote, Synonym
from beetlesgallery.beetles_app.test_fact_game import SCHEDL, WOOD, ReadingCase
from beetlesgallery.beetles_app.test_fact_game_pages import MADE, REAL, draws

BASE = Path(settings.BASE_DIR) / "beetlesgallery"
TEMPLATES = BASE / "templates"
STATIC_JS = BASE / "static" / "js"

_PROSE_DASH_RE = re.compile(r"\u2014|\u2013|&mdash;|&ndash;| - ")
_COMMENT_RE = re.compile(r"\{#.*?#\}|\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}|/\*.*?\*/|<!--.*?-->", re.DOTALL)


class FactCheckCopyAndReviewCleanupTests(ReadingCase):
    def setUp(self):
        super().setUp()
        GamePreference.objects.update_or_create(player=self.anna, defaults={"kept_perks": ["fact_check"]})
        self.client.force_login(self.anna)

    def _make_mcq(self, draw=REAL, focus="hosts"):
        with draws(draw):
            return fact_game.next_question(self.anna, focus=focus)

    def test_scope_reminder_uses_source_not_paper_everywhere(self):
        with draws(REAL):
            q_resp = self.client.post(reverse("fact_game_next"))
        self.assertEqual(q_resp.status_code, 200)
        q_card = q_resp.json()["card"]
        self.assertIn(
            "Check whether the source states this fact, not whether the source's findings are true.",
            q_card,
        )
        self.assertNotIn("whether the paper", q_card)

        page_html = self.client.get(reverse("fact_game")).content.decode("utf-8")
        self.assertIn(
            "You are checking whether the source states the fact, not whether the source's findings are true.",
            page_html,
        )
        self.assertNotIn("whether the paper", page_html)

        how_html = self.client.get(reverse("game_how")).content.decode("utf-8")
        self.assertIn(
            "You are checking whether the source states the fact, not whether the source's findings are true.",
            how_html,
        )
        self.assertNotIn("whether the paper", how_html)

    def test_wrong_option_result_is_crisp_prompts_flag_and_links_taxonomy_browser(self):
        row = self._make_mcq(draw=REAL, focus="hosts")
        wrong_idx = next(i for i in range(len(row.shown["options"])) if i != row.shown["candidate_index"])
        picked_opt = row.shown["options"][wrong_idx]

        resp = self.client.post(
            reverse("fact_game_answer"),
            {"id": row.pk, "pick": f"opt:{wrong_idx}", "source_opened": "1"},
        )
        self.assertEqual(resp.status_code, 200)
        card = resp.json()["card"]

        # Redundant summary box, verbose feedback, and inaccurate "add it on the species page" copy are gone
        self.assertNotIn("You picked", card)
        self.assertNotIn("Our record has", card)
        self.assertNotIn("That costs nothing.", card)
        self.assertNotIn("add it on the species page", card)
        self.assertNotIn("species page", card.lower())
        self.assertNotIn("/taxonomy/species/", card)
        self.assertNotIn('class="fg-says"', card)
        self.assertNotIn('class="fg-ask"', card)
        self.assertNotIn("Did not match our record.", card)
        self.assertNotIn('data-testid="fg-wrong-opt-hint"', card)
        self.assertNotIn("Flag the fact for review below.", card)

        # Crisp verdict, single green-highlighted Our record option, Flag button, and Taxonomy Browser link
        self.assertIn("Not quite", card)
        self.assertEqual(card.count("Our record"), 1)
        self.assertIn("fg-correct", card)
        self.assertIn('data-testid="fg-flag"', card)
        self.assertIn('data-testid="fg-taxonomy-link"', card)
        self.assertIn("View in Taxonomy browser", card)
        expected_href = fact_game.species_link(
            row,
            subject=picked_opt.get("subject") or row.subject,
            section=picked_opt.get("section") or row.section,
        )
        self.assertTrue(expected_href.startswith(f"{reverse('taxonomy_browser')}?"))
        self.assertIn(f'href="{expected_href}"', card)

    def test_made_decoy_failure_omits_add_on_species_page_and_links_taxonomy_browser(self):
        row = self._make_mcq(draw=MADE, focus="hosts")
        resp = self.client.post(
            reverse("fact_game_answer"),
            {"id": row.pk, "pick": "opt:0", "source_opened": "1"},
        )
        self.assertEqual(resp.status_code, 200)
        card = resp.json()["card"]

        self.assertNotIn("We have no record that this source", card)
        self.assertNotIn("None of the above are in our records for this source", card)
        self.assertNotIn('class="fg-says"', card)
        self.assertNotIn('class="fg-ask"', card)
        self.assertNotIn("species page", card.lower())
        self.assertNotIn("/taxonomy/species/", card)
        self.assertIn("all four options were made up.", card)
        self.assertIn("All decoys", card)
        self.assertIn('data-testid="fg-taxonomy-link"', card)
        self.assertIn(f"{reverse('taxonomy_browser')}?", card)

    def test_flagged_confirmation_and_session_review_link_to_taxonomy_browser(self):
        row = self.ask(self.anna, "yes", fact_id="h1", source=WOOD)
        flag_resp = self.client.post(
            reverse("fact_game_flag"),
            {"id": row.pk, "reason": KnowledgeVote.Reason.DOUBTFUL, "text": "Needs a closer look"},
        )
        self.assertEqual(flag_resp.status_code, 200)
        flag_html = flag_resp.json()["flag"]
        self.assertIn("Taxonomy browser", flag_html)
        self.assertIn(f"{reverse('taxonomy_browser')}?species=T-1#kg-hosts", flag_html)
        self.assertNotIn("species page", flag_html.lower())
        self.assertNotIn("/taxonomy/species/", flag_html)

        self.assertEqual(
            game_session_review._fact_species_url(row),
            f"{reverse('taxonomy_browser')}?species=T-1#kg-hosts",
        )


class LegacySpeciesPageRedirectAndLinksTests(ReadingCase):
    def setUp(self):
        super().setUp()
        self.editor = get_user_model().objects.create_user("fact_clean_editor", password="pw")
        AreaGrant.objects.create(user=self.editor, area="facts")

    def test_legacy_species_url_redirects_to_taxonomy_browser_and_panel_still_serves_fragment(self):
        self.client.force_login(self.anna)
        sp_url = reverse("species_page", args=["T-1"])
        browser_target = f"{reverse('taxonomy_browser')}?species=T-1"
        edit_target = f"{reverse('taxonomy_edit')}?species=T-1"

        # Regular user: plain GET and ?edit=1 both redirect to read-only Taxonomy Browser
        self.assertRedirects(self.client.get(sp_url), browser_target, status_code=302, fetch_redirect_response=False)
        self.assertRedirects(
            self.client.get(sp_url, {"edit": "1"}),
            browser_target,
            status_code=302,
            fetch_redirect_response=False,
        )

        # Unknown species still returns 404
        self.assertEqual(self.client.get(reverse("species_page", args=["NO-SUCH-SP"])).status_code, 404)

        # Panel endpoint still serves the Taxonomy Browser fragment
        panel_resp = self.client.get(sp_url, {"panel": "1"})
        self.assertEqual(panel_resp.status_code, 200)
        self.assertContains(panel_resp, 'data-testid="taxon-facts"')

        # Editor: plain GET redirects to Taxonomy Browser, ?edit=1 redirects to Taxonomy Edit (preserving filters)
        self.client.force_login(self.editor)
        self.assertRedirects(self.client.get(sp_url), browser_target, status_code=302, fetch_redirect_response=False)
        self.assertRedirects(
            self.client.get(sp_url, {"edit": "1"}),
            edit_target,
            status_code=302,
            fetch_redirect_response=False,
        )
        self.assertRedirects(
            self.client.get(sp_url, {"edit": "1", "flagged": "1", "contentious": "1"}),
            f"{edit_target}&flagged=1&contentious=1",
            status_code=302,
            fetch_redirect_response=False,
        )

        # Anonymous user still redirects to login
        self.client.logout()
        self.assertRedirects(self.client.get(sp_url), f"{reverse('login')}?next={sp_url}", fetch_redirect_response=False)

    def test_all_python_species_link_helpers_point_to_taxonomy_browser(self):
        Synonym.objects.create(taxon=self.one, name_id="SYN-LINK-1", described_scientific_name="Vetustus linkus")
        t1_browser = f"{reverse('taxonomy_browser')}?species=T-1"

        self.assertEqual(taxon_links.species_browser_url("T-1"), t1_browser)
        self.assertEqual(taxon_links.species_browser_url("T-1", anchor="kg-hosts"), f"{t1_browser}#kg-hosts")
        self.assertEqual(
            taxon_links.subject_browser_url("genus:Testus", anchor="kg-places"),
            f"{reverse('taxonomy_browser')}?subfamily=Scolytinae&tribe=Testini&genus=Testus#kg-places",
        )

        # knowledge.children / beside / find all emit Taxonomy Browser URLs for species
        genus_children = knowledge.children("genus", "Testus")
        t1_card = next(c for c in genus_children if c["species_id"] == "T-1")
        self.assertEqual(t1_card["link"], t1_browser)

        found_syn = knowledge.find("Vetustus")
        self.assertEqual(found_syn[0]["link"], t1_browser)

        # knowledge_edit_views.page_of emits Taxonomy Browser URL for species
        self.assertEqual(knowledge_edit_views.page_of("species:T-1"), t1_browser)

        # morph_game.species_link emits Taxonomy Browser URL anchored at #kg-traits
        dummy_morph = type("Row", (), {"subject": "species:T-1"})()
        self.assertEqual(morph_game.species_link(dummy_morph), f"{t1_browser}#kg-traits")

        # fact_game.species_link emits Taxonomy Browser URL for species and higher taxa
        row = self.hand(self.anna, fact_id="h2", source=SCHEDL)
        self.assertEqual(fact_game.species_link(row), f"{t1_browser}#kg-hosts")


class SiteWideTemplateAndJsSpeciesLinkAuditTests(SimpleTestCase):
    def test_no_templates_or_static_js_emit_navigation_links_to_legacy_species_pages(self):
        # No template should use {% url 'species_page' %} or link users to /taxonomy/species/
        for tpl in TEMPLATES.rglob("*.html"):
            text = tpl.read_text(encoding="utf-8")
            with self.subTest(template=str(tpl.relative_to(BASE))):
                self.assertNotIn("url 'species_page'", text)
                self.assertNotIn('url "species_page"', text)
                self.assertNotRegex(text, r'href="[^"]*?/taxonomy/species/')

        # taxonomy_key.js must not link to /taxonomy/species/ or render a legacy "Species page" button
        tk_js = (STATIC_JS / "taxonomy_key.js").read_text(encoding="utf-8")
        self.assertNotIn("/taxonomy/species/", tk_js)
        self.assertNotIn("Species page", tk_js)

    def test_taxonomy_browser_preserves_hash_and_opens_section_anchor(self):
        tb_html = (TEMPLATES / "beetles" / "taxonomy_browser.html").read_text(encoding="utf-8")
        self.assertIn("if (window.location.hash && url === currentPath) url = url + window.location.hash;", tb_html)

        tf_js = (STATIC_JS / "taxon_facts.js").read_text(encoding="utf-8")
        self.assertIn("var secHash = /^#(kg-[a-z0-9_-]+)$/i.exec", tf_js)

    def test_zero_prose_dashes_in_updated_fact_check_templates(self):
        for rel in (
            "beetles/fact_game.html",
            "beetles/includes/fact_game_question.html",
            "beetles/includes/fact_game_result.html",
            "beetles/includes/fact_game_flagged.html",
            "beetles/includes/fact_game_how.html",
            "beetles/includes/morph_game_result.html",
            "beetles/includes/morph_game_how.html",
        ):
            cleaned = _COMMENT_RE.sub("", (TEMPLATES / rel).read_text(encoding="utf-8"))
            with self.subTest(template=rel):
                self.assertIsNone(_PROSE_DASH_RE.search(cleaned), f"Found prohibited dash in {rel}")
