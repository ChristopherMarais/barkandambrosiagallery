"""
Tests for:
  1. Fact details modal flag button decluttering (.kg-vote has no outer grey box; #kg-why retains clean framing
     when opened).
  2. Publications moved to the very bottom of Taxonomy Browser sections (after Genetic resources #kg-dna),
     zero inline publication <li> rows on initial load, lean panel cache without citation bloat, and lazy-loaded,
     paginated (20/page, uncapped beyond 100), searchable Publications modal and JSON endpoints for both species
     and higher taxa.

Uses small synthetic fixtures only (never real knowledge-graph data).
"""
import re
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from beetlesgallery.beetles_app import access_switches, areas, knowledge, taxonomy_cache
from beetlesgallery.beetles_app.models import AreaGrant, KnowledgeEvidence, KnowledgeFact, KnowledgeSource
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, small_release
from beetlesgallery.beetles_app.testing import make_taxon

User = get_user_model()
STATIC = Path(settings.BASE_DIR) / "beetlesgallery" / "static"
TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates"


def _css_rule_body(css, selector):
    match = re.search(rf"(?:^|\n){re.escape(selector)}\s*\{{([^}}]*)\}}", css)
    return match.group(1) if match else ""


class FactFlagDeclutterTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())

    def test_kg_vote_has_no_outer_box_and_kg_why_keeps_clean_framing(self):
        css = (STATIC / "css" / "taxon_facts.css").read_text(encoding="utf-8")
        vote_body = _css_rule_body(css, ".kg-vote")
        self.assertTrue(vote_body, ".kg-vote rule must exist")
        self.assertNotIn("background", vote_body)
        self.assertNotIn("border", vote_body)
        self.assertNotIn("border-radius", vote_body)
        self.assertNotIn("padding", vote_body)

        why_body = _css_rule_body(css, ".kg-why")
        self.assertTrue(why_body, ".kg-why rule must exist")
        self.assertIn("background: #f9fafb;", why_body)
        self.assertIn("border: 1px solid #e5e7eb;", why_body)
        self.assertIn("border-radius: 0.625rem;", why_body)
        self.assertIn("padding: 0.75rem;", why_body)

    def test_fact_card_flag_button_and_expandable_reason_form_render_cleanly(self):
        # Collapsed by default
        card = self.client.get(reverse("fact_card", args=["f1"]))
        self.assertEqual(card.status_code, 200)
        html = card.content.decode()
        self.assertIn('data-testid="flag-review"', html)
        self.assertIn('data-testid="flag-fact-btn"', html)
        self.assertIn("Flag this fact for review", html)
        self.assertIn('id="kg-why" class="kg-why"', html)
        why_tag = html[html.index('id="kg-why"'):html.index(">", html.index('id="kg-why"')) + 1]
        self.assertIn("hidden", why_tag)

        # Expanded when opened directly via ?flag=1
        flagged = self.client.get(reverse("fact_card", args=["f1"]), {"flag": "1"})
        self.assertEqual(flagged.status_code, 200)
        fhtml = flagged.content.decode()
        fwhy_tag = fhtml[fhtml.index('id="kg-why"'):fhtml.index(">", fhtml.index('id="kg-why"')) + 1]
        self.assertNotIn("hidden", fwhy_tag)


class PublicationsPlacementAndLazyLoadTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        cache.clear()
        taxonomy_cache.clear_local_cache()

    def test_publications_sits_after_genetic_resources_with_zero_inline_rows_on_species_and_group(self):
        # Ensure species T-1 has both DNA (#kg-dna) and publications (#kg-works)
        for query in ({}, {"panel": "1"}):
            html = self.page("T-1", **query).content.decode()
            self.assertIn('id="kg-dna"', html)
            self.assertIn('id="kg-works"', html)
            self.assertGreater(
                html.index('id="kg-works"'),
                html.index('id="kg-dna"'),
                f"Publications must appear after Genetic resources (query={query})",
            )
            self.assertIn('data-testid="kg-section-works"', html)
            self.assertIn('data-testid="publications-open-btn"', html)
            self.assertIn('data-testid="publications-dialog"', html)
            self.assertIn('data-pubs-url="' + reverse("species_publications", args=["T-1"]) + '"', html)
            self.assertIn('<span class="digit-group">3</span> publications', html)
            # Zero inline publication citation <li> items rendered inside #kg-works or the dialog
            works_block = html[html.index('id="kg-works"'):html.index("</dialog>", html.index('id="kg-publications-dialog"'))]
            self.assertNotIn("<li", works_block)
            self.assertNotIn("Wood (1990). On Testus", works_block)
            self.assertNotIn("Schedl (1950). Beetles", works_block)
            self.assertNotIn("Blandford (1896). Not so", works_block)
            # Non-primary-source citations do not leak anywhere in the taxon HTML
            self.assertNotIn("Schedl (1950). Beetles", html)

        # Higher taxon (genus:Testus) has 1 publication via g1 -> renders trigger + modal pointing to group_publications
        for query in ({}, {"panel": "1"}):
            g_resp = self.client.get(reverse("group_page", args=["genus", "Testus"]), query)
            self.assertEqual(g_resp.status_code, 200)
            g_html = g_resp.content.decode()
            self.assertIn('data-testid="kg-section-works"', g_html)
            self.assertIn('data-testid="publications-dialog"', g_html)
            self.assertIn('data-pubs-url="' + reverse("group_publications", args=["genus", "Testus"]) + '"', g_html)
            self.assertIn('<span class="digit-group">1</span> publication', g_html)
            g_works_block = g_html[g_html.index('id="kg-works"'):g_html.index("</dialog>", g_html.index('id="kg-publications-dialog"'))]
            self.assertNotIn("<li", g_works_block)
            self.assertNotIn("Wood (1990). On Testus", g_works_block)

    def test_cached_panel_payloads_store_count_and_url_without_citation_list_bloat(self):
        sp_data = taxonomy_cache.get_species_panel_data("T-1")
        self.assertEqual(sp_data["n_works"], 3)
        self.assertEqual(sp_data["publications_url"], reverse("species_publications", args=["T-1"]))
        self.assertNotIn("works", sp_data)

        grp_data = taxonomy_cache.get_group_panel_data("genus", "Testus")
        self.assertEqual(grp_data["n_works"], 1)
        self.assertEqual(grp_data["publications_url"], reverse("group_publications", args=["genus", "Testus"]))
        self.assertNotIn("works", grp_data)


class PublicationsEndpointPaginationSearchCacheTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        make_taxon(
            "T-SUB",
            scientific_name="Subtribus specimen",
            subfamily="Scolytinae",
            tribe="Testini",
            subtribe="Testina",
            genus="Subtribus",
            species="specimen",
        )
        cache.clear()
        taxonomy_cache.clear_local_cache()

    def _seed_many_publications(self, subject, fact_id, count=105):
        """Attach ``count`` distinct synthetic publications to one fact (exceeding legacy WORKS_LISTED=100)."""
        KnowledgeEvidence.objects.filter(fact__subject=subject).delete()
        fact_obj, _ = KnowledgeFact.objects.get_or_create(
            fact_id=fact_id,
            defaults={
                "subject": subject,
                "section": KnowledgeFact.Section.HOSTS,
                "predicate": "has_host",
                "label": "Synthetic pine",
                "statement": "Synthetic host fact",
                "works": count,
                "in_release": True,
            },
        )
        sources = []
        ev_rows = []
        for idx in range(1, count + 1):
            year = 2050 - idx
            sid = f"bulk-{fact_id}-{idx:03d}"
            doi = f"10.5555/synth.{fact_id}.{idx:03d}"
            sources.append(
                KnowledgeSource(
                    source_id=sid,
                    citation=f"Author{idx:03d}, A. ({year}). Study number {idx:03d} on beetle ecology.",
                    year=year,
                    doi=doi,
                    url=f"https://example.org/pub/{fact_id}/{idx:03d}",
                    kind="paper",
                )
            )
            ev_rows.append(KnowledgeEvidence(fact=fact_obj, source_id=sid, supports=True))
        KnowledgeSource.objects.bulk_create(sources)
        KnowledgeEvidence.objects.bulk_create(ev_rows)
        taxonomy_cache.bump_facts_version(warm=False)

    def test_species_publications_paginates_20_per_page_beyond_100_without_cap(self):
        self._seed_many_publications("species:T-1", "f1", count=105)
        url = reverse("species_publications", args=["T-1"])

        # Page 1: items 1 to 20 of 105 (6 pages total)
        r1 = self.client.get(url)
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.get("Cache-Control"), "private, max-age=60")
        d1 = r1.json()
        self.assertEqual(d1["title"], "Testus unus")
        self.assertEqual(d1["total"], 105)
        self.assertEqual(d1["filtered_total"], 105)
        self.assertEqual(d1["page"], 1)
        self.assertEqual(d1["page_size"], 20)
        self.assertEqual(d1["total_pages"], 6)
        self.assertEqual((d1["start"], d1["end"]), (1, 20))
        self.assertEqual(len(d1["items"]), 20)
        self.assertIn("Author001", d1["items"][0]["citation"])
        self.assertIn("Author020", d1["items"][-1]["citation"])

        # Page 6: items 101 to 105 (proves zero 100-item cap!)
        r6 = self.client.get(url, {"page": 6})
        self.assertEqual(r6.status_code, 200)
        d6 = r6.json()
        self.assertEqual(d6["total"], 105)
        self.assertEqual(d6["page"], 6)
        self.assertEqual(d6["total_pages"], 6)
        self.assertEqual((d6["start"], d6["end"]), (101, 105))
        self.assertEqual(len(d6["items"]), 5)
        self.assertIn("Author101", d6["items"][0]["citation"])
        self.assertIn("Author105", d6["items"][-1]["citation"])

        # Out-of-range page and page_size clamp safely
        r_high = self.client.get(url, {"page": 999, "page_size": 500})
        d_high = r_high.json()
        self.assertEqual(d_high["page_size"], 50)
        self.assertEqual(d_high["total_pages"], 3)
        self.assertEqual(d_high["page"], 3)
        self.assertEqual((d_high["start"], d_high["end"]), (101, 105))

        r_bad = self.client.get(url, {"page": "abc", "page_size": "-5"})
        d_bad = r_bad.json()
        self.assertEqual(d_bad["page"], 1)
        self.assertEqual(d_bad["page_size"], 1)

        # Panel count also shows 105 (not capped at 100) and renders zero inline citation rows
        panel = self.page("T-1", panel=1).content.decode()
        self.assertIn('<span class="digit-group">105</span> publications', panel)
        works_block = panel[panel.index('id="kg-works"'):panel.index("</dialog>", panel.index('id="kg-publications-dialog"'))]
        self.assertNotIn("<li", works_block)
        self.assertNotIn("Author001", works_block)
        self.assertNotIn("Author002", panel)
        self.assertNotIn("Author050", panel)
        self.assertNotIn("Author105", panel)

    def test_group_publications_paginates_beyond_100_across_higher_ranks(self):
        self._seed_many_publications("genus:Testus", "g1", count=103)
        url = reverse("group_publications", args=["genus", "testus"])  # case-insensitive name lookup
        r6 = self.client.get(url, {"page": 6})
        self.assertEqual(r6.status_code, 200)
        data = r6.json()
        self.assertEqual(data["title"], "Testus")
        self.assertEqual(data["total"], 103)
        self.assertEqual(data["total_pages"], 6)
        self.assertEqual((data["start"], data["end"]), (101, 103))
        self.assertEqual(len(data["items"]), 3)
        self.assertIn("Author103", data["items"][-1]["citation"])

        # Subfamily, tribe, and subtribe endpoints also resolve cleanly
        for rank, name in (("subfamily", "Scolytinae"), ("tribe", "Testini"), ("subtribe", "Testina")):
            resp = self.client.get(reverse("group_publications", args=[rank, name]))
            self.assertEqual(resp.status_code, 200, (rank, name))
            self.assertEqual(resp.json()["title"], name)

    def test_search_filters_by_author_title_year_doi_past_item_100_and_resets_pagination(self):
        self._seed_many_publications("species:T-1", "f1", count=105)
        url = reverse("species_publications", args=["T-1"])

        # Author past #100
        d_author = self.client.get(url, {"q": "author104", "page": 5}).json()
        self.assertEqual(d_author["total"], 105)
        self.assertEqual(d_author["filtered_total"], 1)
        self.assertEqual(d_author["page"], 1)
        self.assertEqual(d_author["total_pages"], 1)
        self.assertEqual((d_author["start"], d_author["end"]), (1, 1))
        self.assertIn("Author104", d_author["items"][0]["citation"])

        # Title + year multi-token search past #100 (idx 105 -> year 1945)
        d_title_year = self.client.get(url, {"q": "study 105 1945"}).json()
        self.assertEqual(d_title_year["filtered_total"], 1)
        self.assertEqual(d_title_year["items"][0]["published"], 1945)

        # DOI search past #100 (preserves dots and slashes in DOI)
        d_doi = self.client.get(url, {"q": "10.5555/synth.f1.102"}).json()
        self.assertEqual(d_doi["filtered_total"], 1)
        self.assertEqual(d_doi["items"][0]["doi"], "10.5555/synth.f1.102")

        # Empty match returns clean 0-result payload
        d_none = self.client.get(url, {"q": "nonexistent-author-xyz"}).json()
        self.assertEqual(d_none["total"], 105)
        self.assertEqual(d_none["filtered_total"], 0)
        self.assertEqual(d_none["page"], 1)
        self.assertEqual(d_none["total_pages"], 1)
        self.assertEqual((d_none["start"], d_none["end"]), (0, 0))
        self.assertEqual(d_none["items"], [])

    def test_deduplication_and_safe_links_in_publications_endpoint(self):
        KnowledgeEvidence.objects.filter(fact__subject="species:T-1").delete()
        s1 = KnowledgeSource.objects.create(
            source_id="dedup-1",
            citation="Delta, D. (2021). Bark study.",
            year=2021,
            doi="10.9999/Dedup.2021",
            url="javascript:alert(1)",
            kind="paper",
        )
        s2 = KnowledgeSource.objects.create(
            source_id="dedup-2",
            citation="Delta, D. (2021). Bark study in full.",
            year=2021,
            doi="https://doi.org/10.9999/dedup.2021",
            url="https://example.org/delta-2021",
            kind="paper",
        )
        s3 = KnowledgeSource.objects.create(
            source_id="dedup-db",
            citation="Some Database",
            year=2021,
            doi="",
            url="https://example.org/db",
            kind="database",
        )
        KnowledgeEvidence.objects.create(fact_id="f1", source=s1, supports=True)
        KnowledgeEvidence.objects.create(fact_id="f1", source=s2, supports=True)
        KnowledgeEvidence.objects.create(fact_id="f4", source=s2, supports=True)
        KnowledgeEvidence.objects.create(fact_id="f1", source=s3, supports=True)
        taxonomy_cache.bump_facts_version(warm=False)

        data = self.client.get(reverse("species_publications", args=["T-1"])).json()
        self.assertEqual(data["total"], 1)
        self.assertEqual(len(data["items"]), 1)
        item = data["items"][0]
        self.assertEqual(item["facts"], 2)
        self.assertEqual(item["citation"], "Delta, D. (2021). Bark study in full.")
        self.assertEqual(item["link"], "https://example.org/delta-2021")
        self.assertNotIn("javascript:", item["link"])

    def test_publications_lazy_cache_hits_and_invalidates_on_bump_facts_version(self):
        self.client.get(reverse("image_browser"))  # prime session
        url = reverse("species_publications", args=["T-1"])

        # First call warms taxonomy:pubs:{facts_ver}:species:{hash}
        r1 = self.client.get(url)
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json()["total"], 3)

        # Second call hits cache with zero DB queries against knowledge/taxon tables
        with CaptureQueriesContext(connection) as warm_q:
            r2 = self.client.get(url, {"page": 1, "q": "Wood"})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["filtered_total"], 1)
        warm_sql = " ".join(q["sql"].lower() for q in warm_q)
        for tbl in ("knowledge_evidence", "knowledge_source", "knowledge_fact", "beetles_app_taxon"):
            self.assertNotIn(tbl, warm_sql)

        # Direct helper warm hit executes 0 DB queries
        with CaptureQueriesContext(connection) as direct_q:
            cached = taxonomy_cache.get_taxon_publications("species", "T-1")
        self.assertEqual(len(direct_q), 0)
        self.assertEqual(len(cached["items"]), 3)

        # Adding a publication and calling bump_facts_version invalidates the cache immediately
        KnowledgeSource.objects.bulk_create([
            KnowledgeSource(
                source_id="fresh-pub-1",
                citation="Zeta, Z. (2024). Fresh paper.",
                year=2024,
                doi="10.9999/fresh.2024",
                url="https://example.org/fresh-2024",
                kind="paper",
            )
        ])
        KnowledgeEvidence.objects.bulk_create([
            KnowledgeEvidence(fact_id="f1", source_id="fresh-pub-1", supports=True)
        ])
        # Before version bump (bulk_create bypasses post_save signal), cached value is still 3
        self.assertEqual(self.client.get(url).json()["total"], 3)

        # After bump_facts_version(), new publication appears immediately
        taxonomy_cache.bump_facts_version(warm=False)
        r3 = self.client.get(url)
        self.assertEqual(r3.json()["total"], 4)
        self.assertEqual(self.client.get(url, {"q": "Zeta"}).json()["filtered_total"], 1)

    def test_publications_endpoints_enforce_permissions_methods_and_404s(self):
        sp_url = reverse("species_publications", args=["T-1"])
        grp_url = reverse("group_publications", args=["genus", "Testus"])

        # Visitors are redirected to login
        self.client.logout()
        for url in (sp_url, grp_url):
            self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}", fetch_redirect_response=False)

        # Signed-in user with TAXONOMY_BROWSE taken away (and no edit areas) gets 403
        restricted = User.objects.create_user("no_tax_browse", password="pw")
        access_switches.set_person(
            restricted,
            {areas.TAXONOMY_BROWSE: access_switches.TAKEN},
            self.superuser,
            access_switches.ACCOUNT,
        )
        self.client.force_login(restricted)
        self.assertEqual(self.client.get(sp_url).status_code, 403)
        self.assertEqual(self.client.get(grp_url).status_code, 403)

        # Editor with FACTS still has access even when TAXONOMY_BROWSE is taken away
        AreaGrant.objects.create(user=restricted, area=areas.FACTS)
        restricted._granted_areas = None
        restricted._removed_areas = None
        self.assertEqual(self.client.get(sp_url).status_code, 200)
        self.assertEqual(self.client.get(grp_url).status_code, 200)

        # POST is disallowed (405); unknown species or group returns 404
        self.assertEqual(self.client.post(sp_url).status_code, 405)
        self.assertEqual(self.client.post(grp_url).status_code, 405)
        self.assertEqual(self.client.get(reverse("species_publications", args=["NOPE"])).status_code, 404)
        self.assertEqual(self.client.get(reverse("group_publications", args=["genus", "Nope"])).status_code, 404)

    def test_publications_modal_copy_and_js_have_no_em_en_dashes_or_spaced_hyphens(self):
        html = self.page("T-1", panel=1).content.decode()
        pubs_slice = html[html.index('id="kg-works"'):]
        for forbidden in ("\u2014", "&mdash;", "\u2013", "&ndash;", " - "):
            self.assertNotIn(forbidden, pubs_slice)

        fact_vote_html = (TEMPLATES / "beetles" / "includes" / "fact_vote.html").read_text(encoding="utf-8")
        for forbidden in ("\u2014", "&mdash;", "\u2013", "&ndash;", " - "):
            self.assertNotIn(forbidden, fact_vote_html)

        js = (STATIC / "js" / "taxon_facts.js").read_text(encoding="utf-8")
        self.assertIn("function safeHttpUrl(", js)
        self.assertIn("pubsReqSeq", js)
        self.assertIn("Showing ", js)
        self.assertIn(" to ", js)
        self.assertIn(" of ", js)
        for forbidden in ("\u2014", "&mdash;", "\u2013", "&ndash;"):
            self.assertNotIn(forbidden, js)
        # Check every JS string literal in the publications modal section has no spaced hyphen
        pubs_js = js[js.index("function renderPublicationsPayload("):js.index("function renderFullMorphGlossary(")]
        for literal in re.findall(r'"([^"\\]*)"|\'([^\'\\]*)\'', pubs_js):
            text = literal[0] or literal[1]
            self.assertNotIn(" - ", text)
