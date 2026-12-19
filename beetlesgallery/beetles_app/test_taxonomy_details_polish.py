"""
Tests for Taxonomy Browser Details Polish:
  1. Removal of Previous / N of M / Next pager from the fact modal (read-only & edit mode).
  2. Source counts displayed for every recorded fact (including Morphology, subdivisions, DNA, and zero-works fallback),
     while genus-inherited dashed chips show no bogus source count.
  3. Canonical deduplication of Publications (merging distinct fact counts & best links) and Described-in entries
     (preserving original=True & best URL).
  4. Removal of cluttered inherited-traits inline helper text from Morphology.
  5. Morphology terms guide fi-rr-info button (non-toggling inside <summary>) and standardized glossary dialog.
  6. Median size measurement calculation and rendering inside the Size section (species & higher taxa).
  7. Folding "Shared by its species" into normal section dropdowns on higher taxa (no separate subheading).
  8. "Where sources differ" working across every taxon level (species, genus, tribe, subfamily) and all conflict types.

Uses tiny synthetic fixtures only (never real knowledge-graph data).
"""
import re
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from beetlesgallery.beetles_app import areas, knowledge, morph_glossary
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    KnowledgeDescription,
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeSource,
    KnowledgeTaxon,
)
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, small_release
from beetlesgallery.beetles_app.test_knowledge_shared import family_release, unanimous_release
from beetlesgallery.beetles_app.testing import make_taxon

User = get_user_model()
STATIC = Path(settings.BASE_DIR) / "beetlesgallery" / "static"


class _ButtonTagParser(HTMLParser):
    """Extracts elements matching a data-testid along with their visible text and nested tags."""

    def __init__(self, target_testid):
        super().__init__()
        self.target_testid = target_testid
        self.matches = []
        self._depth = 0
        self._cur = None

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if self._cur is None and attr_map.get("data-testid") == self.target_testid:
            self._cur = {"tag": tag, "attrs": attr_map, "text": [], "children": []}
            self._depth = 1
        elif self._cur is not None:
            self._depth += 1
            self._cur["children"].append((tag, attr_map))

    def handle_data(self, data):
        if self._cur is not None:
            self._cur["text"].append(data)

    def handle_endtag(self, tag):
        if self._cur is not None:
            self._depth -= 1
            if self._depth == 0:
                self._cur["visible_text"] = "".join(self._cur["text"]).strip()
                self.matches.append(self._cur)
                self._cur = None


def _extract_testid(html, testid):
    p = _ButtonTagParser(testid)
    p.feed(html)
    return p.matches


class FactModalNoPagerTests(KnowledgeCase):
    """Requirement 1: No Previous / N of M / Next pager in fact modal (read-only or edit mode)."""

    def setUp(self):
        super().setUp()
        self.load(small_release())
        self.editor = User.objects.create_user("polish_editor", password="pw")
        AreaGrant.objects.create(user=self.editor, area=areas.FACTS)

    def test_fact_card_and_js_have_no_previous_next_modal_pager(self):
        for actor, query in ((self.user, {}), (self.editor, {"edit": "1"})):
            self.client.force_login(actor)
            card_html = self.client.get(reverse("fact_card", args=["f1"]), query).content.decode()
            self.assertNotIn("kg-nav", card_html)
            self.assertNotIn("data-kg-step", card_html)
            self.assertNotIn(">Previous<", card_html)
            self.assertNotIn(">Next<", card_html)

        js = (STATIC / "js" / "taxon_facts.js").read_text(encoding="utf-8")
        css = (STATIC / "css" / "taxon_facts.css").read_text(encoding="utf-8")
        for needle in ("kg-nav", "data-kg-step", "showPlace", "factsOnPage", "Previous"):
            self.assertNotIn(needle, js)
        self.assertNotIn(".kg-nav", css)


class SourceCountsAcrossSectionsTests(KnowledgeCase):
    """Requirement 2: Every recorded fact displays its source count (including Morphology, subdivisions, DNA)."""

    def setUp(self):
        super().setUp()
        for i in (3, 4, 5):
            make_taxon(f"T-{i}", scientific_name=f"Testus no{i}", genus="Testus", species=f"no{i}", tribe="Testini", subfamily="Scolytinae")
        self.load(family_release())

    def test_morphology_subdivisions_and_dna_show_one_and_multi_source_counts(self):
        # Add a multi-source morphology trait and a zero-works trait with 2 supporting evidence rows
        KnowledgeFact.objects.create(
            fact_id="t-multi",
            subject="species:T-1",
            section=KnowledgeFact.Section.TRAITS,
            predicate="has_character_state",
            target="pronotum.shape",
            label="cylindrical",
            group="pronotum",
            region="thorax",
            aspect="shape",
            works=3,
            in_release=True,
        )
        zero_trait = KnowledgeFact.objects.create(
            fact_id="t-zero-fallback",
            subject="species:T-1",
            section=KnowledgeFact.Section.TRAITS,
            predicate="has_character_state",
            target="elytra.surface",
            label="shining",
            group="elytra",
            region="elytra",
            aspect="surface",
            works=0,
            in_release=True,
        )
        src1 = KnowledgeSource.objects.get(pk="doi:a")
        src2 = KnowledgeSource.objects.get(pk="doi:b")
        KnowledgeEvidence.objects.create(fact=zero_trait, source=src1, supports=True)
        KnowledgeEvidence.objects.create(fact=zero_trait, source=src2, supports=True)

        for query in ({}, {"panel": "1"}):
            html = self.page("T-1", **query).content.decode()
            # 1-source morphology trait (f6: tuberculate) displays "1 source"
            traits_block = html[html.index('id="kg-traits"'):html.index("</details>", html.index('id="kg-traits"'))]
            self.assertIn("tuberculate", traits_block)
            self.assertIn('· <span class="digit-group">1</span> source', traits_block)
            self.assertIn('· <span class="digit-group">3</span> sources', traits_block)
            self.assertIn("shining", traits_block)
            self.assertIn('· <span class="digit-group">2</span> sources', traits_block)

            # 1-source subdivision pill (Chiapas) and genetic resource record (COI) also display "1 source"
            places_block = html[html.index('id="kg-places"'):html.index("</details>", html.index('id="kg-places"'))]
            self.assertIn("Chiapas", places_block)
            self.assertIn('· <span class="digit-group">1</span> source', places_block)

            dna_block = html[html.index('id="kg-dna"'):html.index("</details>", html.index('id="kg-dna"'))]
            self.assertIn("Genetic resources", dna_block)
            self.assertNotIn("DNA records", dna_block)
            self.assertIn("COI", dna_block)
            self.assertIn('· <span class="digit-group">1</span> source', dna_block)

    def test_species_never_render_inherited_dashed_traits_or_genus_hints(self):
        # Species with no facts (T-5) must NEVER inherit traits or hints from genus:Testus
        for query in ({}, {"panel": "1"}):
            html = self.page("T-5", **query).content.decode()
            self.assertEqual(_extract_testid(html, "inherited-trait-pill"), [])
            self.assertEqual(_extract_testid(html, "of-genus"), [])
            self.assertNotIn("from its genus", html)
            self.assertNotIn("from genus", html)
            self.assertNotIn('data-testid="from-group"', html)
            self.assertNotIn("with a dashed line", html)
            self.assertNotIn("at least 80% of the species of", html)


class SourceDeduplicationTests(KnowledgeCase):
    """Requirement 3: Deduplicate Publications (works_about) and Described-in (descriptions_about)."""

    def setUp(self):
        super().setUp()
        self.load(small_release())

    def test_works_about_deduplicates_by_doi_and_normalized_citation_without_double_counting(self):
        KnowledgeEvidence.objects.filter(fact__subject="species:T-1").delete()
        s_doi_1 = KnowledgeSource.objects.create(
            source_id="dup-doi-1",
            citation="Alpha, A. (2020). Bark Beetles.",
            year=2020,
            doi="10.9999/Synth.2020",
            url="",
            kind="paper",
        )
        s_doi_2 = KnowledgeSource.objects.create(
            source_id="dup-doi-2",
            citation="Alpha, A. (2020). Bark Beetles of the North.",
            year=2020,
            doi="https://doi.org/10.9999/synth.2020",
            url="https://example.org/alpha-2020",
            kind="paper",
        )
        # Same citation with extra spaces, trailing period omitted, HTML entity, missing year, no DOI
        s_cit_1 = KnowledgeSource.objects.create(
            source_id="dup-cit-1",
            citation="Beta &amp; Gamma (2015). Wood borers.",
            year=2015,
            doi="",
            url="https://example.org/beta-2015",
            kind="paper",
        )
        s_cit_2 = KnowledgeSource.objects.create(
            source_id="dup-cit-2",
            citation="beta & gamma  (2015). wood borers",
            year=None,
            doi="",
            url="",
            kind="abstract",
        )
        # Distinct year with identical short citation and no DOI must stay separate
        s_diff_year = KnowledgeSource.objects.create(
            source_id="distinct-yr",
            citation="Beta & Gamma (2015). Wood borers.",
            year=2018,
            doi="",
            url="",
            kind="paper",
        )

        # Back f1 with BOTH s_doi_1 and s_doi_2 (must count f1 ONCE!), and f4 with s_doi_2 -> total 2 distinct facts
        KnowledgeEvidence.objects.create(fact_id="f1", source=s_doi_1, supports=True)
        KnowledgeEvidence.objects.create(fact_id="f1", source=s_doi_2, supports=True)
        KnowledgeEvidence.objects.create(fact_id="f4", source=s_doi_2, supports=True)

        # Back f5 with BOTH s_cit_1 and s_cit_2 (1 distinct fact)
        KnowledgeEvidence.objects.create(fact_id="f5", source=s_cit_1, supports=True)
        KnowledgeEvidence.objects.create(fact_id="f5", source=s_cit_2, supports=True)

        # Back f6 with s_diff_year
        KnowledgeEvidence.objects.create(fact_id="f6", source=s_diff_year, supports=True)

        works, total = knowledge.works_about("species:T-1")
        self.assertEqual(total, 3)
        self.assertEqual(len(works), 3)

        # First entry is the merged DOI paper with 2 distinct facts (not 3!), longest citation, and safe URL
        self.assertEqual(works[0]["facts"], 2)
        self.assertEqual(works[0]["citation"], "Alpha, A. (2020). Bark Beetles of the North.")
        self.assertEqual(works[0]["link"], "https://example.org/alpha-2020")
        self.assertEqual(works[0]["published"], 2020)

        # Beta & Gamma 2015 merged cleanly and preserved its safe link and non-null year
        beta_2015 = next(w for w in works if w["published"] == 2015)
        self.assertEqual(beta_2015["facts"], 1)
        self.assertEqual(beta_2015["link"], "https://example.org/beta-2015")

        # Rendered Publications header reflects deduplicated count
        panel = self.page("T-1", panel=1).content.decode()
        self.assertIn('<span class="digit-group">3</span> publications', panel)

    def test_descriptions_about_deduplicates_and_preserves_original_and_best_url(self):
        KnowledgeDescription.objects.filter(subject="species:T-1").delete()
        KnowledgeDescription.objects.create(
            subject="species:T-1",
            citation="Wood, S. L. (1990). On &lt;i&gt;Testus&lt;/i&gt;.",
            year=1990,
            url="javascript:alert(1)",
            original=False,
        )
        KnowledgeDescription.objects.create(
            subject="species:T-1",
            citation="Wood, S. L. (1990).  On Testus",
            year=None,
            url="https://example.org/wood-1990/",
            original=True,
        )
        KnowledgeDescription.objects.create(
            subject="species:T-1",
            citation="Wood (1990) Testus monograph",
            year=1990,
            url="https://example.org/wood-1990",
            original=False,
        )
        KnowledgeDescription.objects.create(
            subject="species:T-1",
            citation="Schedl, K. E. (1955). Redescription.",
            year=1955,
            url="",
            original=False,
        )

        described = knowledge.descriptions_about("species:T-1")
        self.assertEqual(len(described), 2)
        first = described[0]
        self.assertTrue(first.original)
        self.assertEqual(first.year, 1990)
        self.assertEqual(first.url, "https://example.org/wood-1990/")
        self.assertEqual(first.citation, "Wood, S. L. (1990). On Testus.")

        panel = self.page("T-1", panel=1).content.decode()
        self.assertIn('<span class="digit-group">2</span> descriptions', panel)
        self.assertIn("First description", panel)
        self.assertNotIn("javascript:alert", panel)


class MorphologyGlossaryDialogTests(KnowledgeCase):
    """Requirement 5: Morphology info icon (fi-rr-info) inside <summary> + standardized glossary modal."""

    def setUp(self):
        super().setUp()
        self.load(small_release())

    def test_morphology_info_button_and_glossary_dialog_render_on_full_page_and_panel(self):
        for query in ({}, {"panel": "1"}):
            html = self.page("T-1", **query).content.decode()
            btns = _extract_testid(html, "morph-info-btn")
            self.assertEqual(len(btns), 1)
            btn = btns[0]
            self.assertEqual(btn["tag"], "button")
            self.assertEqual(btn["visible_text"], "")
            self.assertEqual(btn["attrs"].get("aria-label"), "Morphology terms guide")
            self.assertEqual(btn["attrs"].get("title"), "Morphology terms guide")
            self.assertEqual(btn["attrs"].get("aria-controls"), "kg-morph-glossary-dialog")
            self.assertIn("hit-area", btn["attrs"].get("class", ""))
            self.assertIn("text-gray-700", btn["attrs"].get("class", ""))
            self.assertEqual(len(btn["children"]), 1)
            self.assertIn("fi-rr-info", btn["children"][0][1].get("class", ""))

            dialogs = _extract_testid(html, "morph-glossary-dialog")
            self.assertEqual(len(dialogs), 1)
            dlg = dialogs[0]
            self.assertEqual(dlg["tag"], "dialog")
            self.assertEqual(dlg["attrs"].get("id"), "kg-morph-glossary-dialog")
            self.assertEqual(dlg["attrs"].get("role"), "dialog")
            self.assertEqual(dlg["attrs"].get("aria-modal"), "true")
            self.assertEqual(dlg["attrs"].get("data-glossary-url"), reverse("morphology_glossary"))

            # Includes filter input, context-aware shown terms (including character-state pills like Tuberculate),
            # body parts, trait attributes, lazy-loaded full glossary, and authoritative sources; no dashed-chip note
            self.assertIn("data-kg-morph-search", html)
            self.assertIn('data-testid="morph-glossary-shown"', html)
            self.assertIn('data-testid="morph-glossary-all-wrap"', html)
            self.assertIn('data-testid="morph-glossary-sources"', html)
            self.assertNotIn('data-testid="morph-dashed-note"', html)
            self.assertNotIn("Dashed chips", html)

            shown_block = html[
                html.index('data-testid="morph-glossary-shown"'):html.index(
                    "</dl>", html.index('data-testid="morph-glossary-shown"')
                )
            ]
            for shown_term in ("Tuberculate", "Flat", "Convex", "Frons", "Elytral declivity", "Interstriae"):
                self.assertIn(f"<dt>{shown_term}</dt>", shown_block)

            for term in (
                "Frons",
                "Epistoma",
                "Antenna",
                "Pronotum",
                "Scutellum",
                "Elytra",
                "Elytral declivity",
                "Abdomen / sternites",
                "Legs / protibiae",
                "Sculpture / surface",
                "Punctation",
                "Vestiture",
                "Armature",
                "Slope &amp; curvature",
                "Harris, R. A. (1979)",
                "Torre-Bueno Glossary of Entomology",
            ):
                self.assertIn(term, html)

        js = (STATIC / "js" / "taxon_facts.js").read_text(encoding="utf-8")
        self.assertIn('"[data-kg-morph-info]"', js)
        self.assertIn('"[data-kg-morph-search]"', js)
        self.assertIn('"[data-kg-morph-all-wrap]"', js)
        self.assertIn("e.preventDefault();", js)
        self.assertIn("e.stopPropagation();", js)
        self.assertIn('getElementById("kg-morph-glossary-dialog")', js)

    def test_morphology_info_icon_css_is_dark_grey_and_upright(self):
        css = (STATIC / "css" / "taxon_facts.css").read_text(encoding="utf-8")
        self.assertIn(".kg i:not(.fi) { font-style: italic; }", css)
        self.assertNotIn("\n.kg i { font-style: italic; }", css)
        info_rule = re.search(r"\.kg-section-info-btn\s*\{([^}]*)\}", css)
        self.assertIsNotNone(info_rule)
        self.assertIn("color: #374151;", info_rule.group(1))
        self.assertIn("border: 0;", info_rule.group(1))
        self.assertIn("background: transparent;", info_rule.group(1))
        self.assertIn("box-shadow: none;", info_rule.group(1))
        info_icon_rule = re.search(r"\.kg-section-info-btn i\s*\{([^}]*)\}", css)
        self.assertIsNotNone(info_icon_rule)
        self.assertIn("color: #374151;", info_icon_rule.group(1))
        self.assertIn("font-style: normal;", info_icon_rule.group(1))
        dlg_icon_rule = re.search(r"\.kg-dialog-icon\s*\{([^}]*)\}", css)
        self.assertIsNotNone(dlg_icon_rule)
        self.assertIn("color: #374151;", dlg_icon_rule.group(1))
        self.assertIn("font-style: normal;", dlg_icon_rule.group(1))


class MorphologyGlossaryModuleAndEndpointTests(KnowledgeCase):
    """Comprehensive morphology glossary matching (character states + specialized parts) and JSON endpoint."""

    def test_character_states_and_inflections_match_in_shown_before_parts(self):
        traits_list = [
            (
                "elytral declivity",
                [
                    (
                        "sculpture",
                        [
                            SimpleNamespace(label="tuberculate"),
                            SimpleNamespace(label="finely reticulate"),
                            SimpleNamespace(label="not carinate"),
                            SimpleNamespace(label="subretuse"),
                            SimpleNamespace(label="shagreened"),
                            SimpleNamespace(label="alutaceous"),
                        ],
                    ),
                    (
                        "vestiture",
                        [
                            SimpleNamespace(label="glabrous"),
                            SimpleNamespace(label="subtuberculate"),
                            SimpleNamespace(label="sclerotised"),
                        ],
                    ),
                ],
            ),
            (
                "antennal club",
                [
                    (
                        "suture",
                        [
                            SimpleNamespace(label="procurved"),
                            SimpleNamespace(label="emarginate"),
                            SimpleNamespace(label="serrated"),
                            SimpleNamespace(label="plano-convex"),
                        ],
                    ),
                ],
            ),
        ]
        result = morph_glossary.build_morph_glossary(traits_list)
        shown_map = dict(result["shown"])
        shown_terms = [term for term, _ in result["shown"]]

        for expected in (
            "Tuberculate",
            "Reticulate",
            "Carinate",
            "Retuse",
            "Shagreened",
            "Alutaceous",
            "Glabrous",
            "Sclerotized",
            "Procurved",
            "Emarginate",
            "Serrate",
            "Planoconvex",
            "Elytral declivity",
            "Antennal club",
        ):
            self.assertIn(expected, shown_map)
            self.assertTrue(shown_map[expected].endswith("."))

        # Character-state definitions appear prominently ahead of body parts and generic attributes
        self.assertLess(shown_terms.index("Tuberculate"), shown_terms.index("Elytral declivity"))
        self.assertLess(shown_terms.index("Reticulate"), shown_terms.index("Antennal club"))
        self.assertLess(shown_terms.index("Carinate"), shown_terms.index("Sculpture / surface"))

    def test_specialized_anatomical_structures_match_accurately(self):
        parts = [
            ("abdominal ventrite", "Abdominal ventrite"),
            ("mycangium", "Mycangium"),
            ("procoxa", "Procoxa"),
            ("hypomeron", "Hypomeron"),
            ("aedeagus", "Aedeagus"),
            ("antennal scrobe", "Antennal scrobe"),
            ("pronotal anterior slope", "Pronotal anterior slope"),
            ("elytral epipleuron", "Elytral epipleuron"),
            ("elytral humeral angle", "Elytral humeral angle"),
            ("prosternal process", "Prosternal process"),
            ("spiculum gastrale", "Spiculum gastrale"),
            ("penis apodeme", "Penis apodeme"),
            ("spermatheca", "Spermatheca"),
            ("proventriculus", "Proventriculus"),
            ("stridulatory organ", "Stridulatory organ"),
            ("pygidium", "Pygidium"),
            ("pregula", "Pregula"),
        ]
        traits_list = [(raw, [("shape", [SimpleNamespace(label="cylindrical")])]) for raw, _ in parts]
        shown_map = dict(morph_glossary.build_morph_glossary(traits_list)["shown"])
        for _, expected in parts:
            self.assertIn(expected, shown_map)
            self.assertGreater(len(shown_map[expected]), 15)

    def test_no_false_positive_substring_matches_and_negations_resolve_cleanly(self):
        traits_list = [
            (
                "body",
                [
                    (
                        "colour",
                        [
                            SimpleNamespace(label="reddish-brown"),
                            SimpleNamespace(label="evident"),
                            SimpleNamespace(label="escalate"),
                            SimpleNamespace(label="subequal"),
                            SimpleNamespace(label="not reticulate"),
                        ],
                    ),
                ],
            ),
        ]
        shown_terms = [term for term, _ in morph_glossary.build_morph_glossary(traits_list)["shown"]]
        self.assertEqual(shown_terms, ["Reticulate", "Body", "Colour"])

    def test_morphology_glossary_json_endpoint_requires_auth_and_returns_full_glossary(self):
        url = reverse("morphology_glossary")
        self.client.logout()
        anon = self.client.get(url)
        self.assertEqual(anon.status_code, 302)

        self.client.force_login(self.user)
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertIn("private", resp.headers.get("Cache-Control", ""))
        self.assertIn("Cookie", resp.headers.get("Vary", ""))

        data = resp.json()
        self.assertGreaterEqual(data["count"], 250)
        self.assertEqual(len(data["terms"]), data["count"])
        term_map = {item["term"]: item for item in data["terms"]}
        for expected in (
            "Alutaceous",
            "Asperate",
            "Carinate",
            "Emarginate",
            "Mycangium",
            "Hypomeron",
            "Procoxa",
            "Reticulate",
            "Shagreened",
            "Tuberculate",
            "Uncus",
        ):
            self.assertIn(expected, term_map)
            self.assertTrue(term_map[expected]["definition"].endswith("."))
        self.assertGreaterEqual(len(data["sources"]), 4)
        self.assertTrue(any("Harris" in s["citation"] for s in data["sources"]))
        self.assertTrue(any("Torre-Bueno" in s["citation"] for s in data["sources"]))

    def test_morphology_glossary_uses_no_em_dashes_or_spaced_en_dashes(self):
        payload = morph_glossary.full_glossary_payload()
        for entry in payload["terms"]:
            for field in ("term", "definition"):
                val = entry[field]
                self.assertNotIn("\u2014", val, f"Em-dash in {entry['term']} ({field})")
                self.assertNotIn(" \u2013 ", val, f"Spaced en-dash in {entry['term']} ({field})")
        for src in payload["sources"]:
            cit = src["citation"]
            self.assertNotIn("\u2014", cit, f"Em-dash in source: {cit}")
            self.assertNotIn(" \u2013 ", cit, f"Spaced en-dash in source: {cit}")
        tpl = (
            Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles" / "includes" / "taxon_facts.html"
        ).read_text(encoding="utf-8")
        dlg_src = tpl[tpl.index('id="kg-morph-glossary-dialog"'):tpl.index("</dialog>", tpl.index('id="kg-morph-glossary-dialog"'))]
        for forbidden in ("\u2014", "&mdash;", " \u2013 ", " &ndash; "):
            self.assertNotIn(forbidden, dlg_src)


class MedianSizeTests(KnowledgeCase):
    """Requirement 6: Median size measurement computed and displayed in the Size section."""

    def setUp(self):
        super().setUp()
        self.load(small_release())

    def test_median_calculation_for_exact_range_odd_even_and_multi_dimensions(self):
        # small_release already has f5 ("2–2.5 mm", body length -> midpoint 2.25)
        KnowledgeFact.objects.create(
            fact_id="sz-2",
            subject="species:T-1",
            section=KnowledgeFact.Section.SIZE,
            predicate="has_measurement",
            label="3 mm",
            aspect="body length",
            works=2,
            in_release=True,
        )
        KnowledgeFact.objects.create(
            fact_id="sz-3",
            subject="species:T-1",
            section=KnowledgeFact.Section.SIZE,
            predicate="has_measurement",
            label="2.4 mm",
            aspect="body length",
            works=1,
            in_release=True,
        )
        # Second dimension: even count (0.8 and 1.0 -> median 0.9 mm)
        KnowledgeFact.objects.create(
            fact_id="sz-w1",
            subject="species:T-1",
            section=KnowledgeFact.Section.SIZE,
            predicate="has_measurement",
            label="0.8 mm",
            aspect="body width",
            works=1,
            in_release=True,
        )
        KnowledgeFact.objects.create(
            fact_id="sz-w2",
            subject="species:T-1",
            section=KnowledgeFact.Section.SIZE,
            predicate="has_measurement",
            label="1 mm",
            aspect="body width",
            works=1,
            in_release=True,
        )
        # Non-measurement comparison ignored cleanly
        KnowledgeFact.objects.create(
            fact_id="sz-cmp",
            subject="species:T-1",
            section=KnowledgeFact.Section.SIZE,
            predicate="larger_than",
            label="Testus duo",
            aspect="larger than",
            works=1,
            in_release=True,
        )

        # Odd count for body length: [2.25, 2.4, 3.0] -> median 2.4 mm
        page = self.page("T-1", panel=1)
        meds = page.context["size_medians"]
        self.assertEqual([(m["label"], m["formatted"], m["count"]) for m in meds], [
            ("Median body length", "2.4 mm", 3),
            ("Median body width", "0.9 mm", 2),
        ])
        html = page.content.decode()
        self.assertIn('data-testid="size-medians"', html)
        self.assertIn("Median body length", html)
        self.assertIn("2.4 mm", html)
        self.assertIn("across", html)
        self.assertIn("Median body width", html)
        self.assertIn("0.9 mm", html)

        # Even count for body length: add 4 mm -> [2.25, 2.4, 3.0, 4.0] -> median 2.7 mm
        KnowledgeFact.objects.create(
            fact_id="sz-4",
            subject="species:T-1",
            section=KnowledgeFact.Section.SIZE,
            predicate="has_measurement",
            label="4 mm",
            aspect="body length",
            works=1,
            in_release=True,
        )
        meds_even = self.page("T-1").context["size_medians"]
        self.assertEqual(meds_even[0]["formatted"], "2.7 mm")
        self.assertEqual(meds_even[0]["count"], 4)

    def test_higher_taxon_renders_median_body_length_only_when_direct_or_all_daughters_measured_uncontested(self):
        # Raw small_release() has T-2 without a measurement fact and with a size_outlier conflict -> NO partial median on genus:Testus
        partial_html = self.client.get(reverse("group_page", args=["genus", "Testus"]), {"panel": "1"}).content.decode()
        self.assertNotIn('data-testid="size-medians"', partial_html)

        # Once ALL real daughter species (T-1 and T-2) have sourced uncontested body-length measurements (and no size conflict),
        # genus:Testus renders the unanimous daughter median body length ([2.25, 3.0] -> 2.625 -> "2.62 mm" or 2.75 -> "2.5 mm")
        from beetlesgallery.beetles_app.models import KnowledgeConflict
        KnowledgeConflict.objects.filter(conflict_id="c3").delete()
        KnowledgeFact.objects.create(
            fact_id="sz-t2-len",
            subject="species:T-2",
            section=KnowledgeFact.Section.SIZE,
            predicate="has_measurement",
            label="2.75 mm",
            aspect="body length",
            level="high",
            works=1,
            in_release=True,
        )
        genus_html = self.client.get(reverse("group_page", args=["genus", "Testus"]), {"panel": "1"}).content.decode()
        self.assertIn('id="kg-size"', genus_html)
        self.assertIn('data-testid="size-medians"', genus_html)
        self.assertIn("Median body length", genus_html)
        self.assertIn("2.5 mm", genus_html)


class HigherTaxonFoldedSharedTests(KnowledgeCase):
    """Requirement 7: Fold unanimous species facts cleanly into normal dropdown sections on higher taxa."""

    def setUp(self):
        super().setUp()
        for i in (3, 4):
            make_taxon(f"T-{i}", scientific_name=f"Testus no{i}", genus="Testus", species=f"no{i}", tribe="Testini", subfamily="Scolytinae")
        self.load(unanimous_release())

    def test_unanimous_items_render_inside_normal_dropdowns_with_sources_and_zero_clutter(self):
        # Remove the single direct genus host fact g1 so genus:Testus has 0 direct facts, ONLY unanimous species facts
        KnowledgeFact.objects.filter(pk="g1").update(in_release=False)

        for query in ({}, {"panel": "1"}):
            html = self.client.get(reverse("group_page", args=["genus", "Testus"]), query).content.decode()
            self.assertNotIn("Shared by its species", html)
            self.assertNotIn('id="kg-shared"', html)
            self.assertNotIn("About the genus as a whole", html)
            self.assertNotIn("Across species", html)
            self.assertNotIn("across species", html)
            self.assertNotIn("species with records", html)

            # Normal Host plants, Distribution, and Morphology dropdowns render unanimous items with sources
            self.assertIn('id="kg-hosts"', html)
            self.assertIn('data-testid="shared-section-hosts"', html)
            self.assertIn("Pinaceae", html)
            self.assertIn('data-testid="fact-primary-source"', html)

            self.assertIn('id="kg-places"', html)
            self.assertIn('data-testid="shared-section-places"', html)
            self.assertIn("Mexico", html)

            self.assertIn('id="kg-traits"', html)
            self.assertIn('data-testid="shared-trait-pill"', html)
            self.assertIn("flat", html)
            # Morphology info icon is also present on higher-taxon Morphology section
            self.assertIn('data-testid="morph-info-btn"', html)

        # Adding a 5th species without records immediately prevents stale 4-of-4 entries from rendering
        make_taxon("T-5", scientific_name="Testus no5", genus="Testus", species="no5", tribe="Testini", subfamily="Scolytinae")
        partial_html = self.client.get(reverse("group_page", args=["genus", "Testus"]), {"panel": "1"}).content.decode()
        self.assertNotIn('data-testid="shared-section-hosts"', partial_html)
        self.assertNotIn('data-testid="shared-section-places"', partial_html)
        self.assertNotIn('data-testid="shared-trait-pill"', partial_html)
        # And species T-5 never gets any genus hint
        sp_html = self.page("T-5").content.decode()
        self.assertNotIn("#kg-hosts", sp_html)
        self.assertNotIn("#kg-shared", sp_html)
        self.assertNotIn('data-testid="of-genus"', sp_html)


class ConflictsEveryTaxonLevelTests(KnowledgeCase):
    """Requirement 8: 'Where sources differ' works at species, genus, tribe, and subfamily levels."""

    def setUp(self):
        super().setUp()
        self.load(small_release())

    def test_species_catches_all_five_conflict_kinds_without_duplicates(self):
        # Rule 3: has_natural_enemy vs not_associated_with on same target
        KnowledgeFact.objects.create(
            fact_id="assoc-pos",
            subject="species:T-1",
            section=KnowledgeFact.Section.ORGANISMS,
            predicate="has_natural_enemy",
            target="gbif:99",
            label="Predatorius rex (L.)",
            group="beetles",
            works=2,
            in_release=True,
        )
        KnowledgeFact.objects.create(
            fact_id="assoc-neg",
            subject="species:T-1",
            section=KnowledgeFact.Section.ORGANISMS,
            predicate="not_associated_with",
            target="gbif:99",
            label="Predatorius rex (L.)",
            group="beetles",
            works=1,
            in_release=True,
        )
        # Rule 4: two conflicting has_character_state facts on same (target, sex) with NO KnowledgeConflict row
        KnowledgeFact.objects.create(
            fact_id="char-a",
            subject="species:T-1",
            section=KnowledgeFact.Section.TRAITS,
            predicate="has_character_state",
            target="pronotum.colour",
            label="black",
            group="pronotum",
            region="thorax",
            aspect="colour",
            works=3,
            in_release=True,
        )
        KnowledgeFact.objects.create(
            fact_id="char-b",
            subject="species:T-1",
            section=KnowledgeFact.Section.TRAITS,
            predicate="has_character_state",
            target="pronotum.colour",
            label="yellowish-brown",
            group="pronotum",
            region="thorax",
            aspect="colour",
            works=1,
            in_release=True,
        )
        # Rule 5: standalone fact with against > 0 (not covered by any explicit conflict or host/assoc pair)
        KnowledgeFact.objects.create(
            fact_id="disp-1",
            subject="species:T-1",
            section=KnowledgeFact.Section.PLACES,
            predicate="occurs_in",
            target="country:BR",
            label="Brazil",
            group="Brazil",
            region="South America",
            works=2,
            against=1,
            disputed=True,
            in_release=True,
        )

        page = self.page("T-1", panel=1)
        by_topic = {c["topic"]: c for c in page.context["conflicts"]}
        # Existing Rule 1 (frons shape) + Rule 2 (Pinus radiata) stay single, not duplicated
        self.assertIn("frons shape", by_topic)
        self.assertIn("Pinus radiata", by_topic)
        # Rule 3 (associate)
        self.assertIn("Predatorius rex", by_topic)
        self.assertEqual([s["says"] for s in by_topic["Predatorius rex"]["sides"]], ["a natural enemy", "not associated"])
        # Rule 4 (implicit character state conflict)
        self.assertIn("pronotum colour", by_topic)
        self.assertEqual([s["says"] for s in by_topic["pronotum colour"]["sides"]], ["black", "yellowish-brown"])
        # Rule 5 (disputed / against > 0 fact)
        self.assertIn("Brazil", by_topic)
        self.assertEqual([s["says"] for s in by_topic["Brazil"]["sides"]], ["Supported", "Contradicted"])
        self.assertEqual(by_topic["Brazil"]["sides"][1]["against"], 1)

        html = page.content.decode()
        self.assertIn('id="kg-differ"', html)
        self.assertIn("Predatorius rex", html)
        self.assertIn("Pronotum colour", html)
        self.assertIn("Brazil", html)
        self.assertIn("Contradicted", html)

    def test_higher_taxa_aggregate_member_species_conflicts_at_genus_tribe_and_subfamily(self):
        # Add a direct genus-level disputed fact to confirm direct + species conflicts both appear
        KnowledgeFact.objects.create(
            fact_id="g-disp",
            subject="genus:Testus",
            section=KnowledgeFact.Section.HOSTS,
            predicate="has_host",
            target="gbif:77",
            label="Abies alba Mill.",
            group="Pinaceae",
            works=2,
            against=2,
            disputed=True,
            in_release=True,
        )

        for rank, name in (("genus", "Testus"), ("tribe", "Testini"), ("subfamily", "Scolytinae")):
            for query in ({}, {"panel": "1"}):
                with self.subTest(rank=rank, query=query):
                    resp = self.client.get(reverse("group_page", args=[rank, name]), query)
                    self.assertEqual(resp.status_code, 200)
                    html = resp.content.decode()
                    self.assertIn('id="kg-differ"', html)
                    self.assertIn("Where sources differ", html)
                    # Species-level conflicts from Testus unus & Testus duo appear with clickable species links
                    self.assertIn("Testus unus", html)
                    self.assertIn('data-taxon-rank="species" data-species-id="T-1"', html)
                    self.assertIn("Pinus radiata", html)
                    self.assertIn("Frons shape", html)
                    self.assertIn("Testus duo", html)
                    if rank == "genus":
                        self.assertIn("Abies alba", html)

    def test_higher_taxon_conflicts_queries_stay_constant_with_more_species(self):
        with CaptureQueriesContext(connection) as base_queries:
            base_items = knowledge.conflicts("genus:Testus", [])
        self.assertTrue(base_items)
        self.assertLessEqual(len(base_queries), 12)

        # Add 5 more member species with conflicts — query count must stay O(1) (no N+1 per species)
        for idx in range(3, 8):
            sid = f"T-{idx}"
            make_taxon(
                valid_species_id=sid,
                scientific_name=f"Testus extra{idx}",
                genus="Testus",
                tribe="Testini",
                subfamily="Scolytinae",
            )
            KnowledgeFact.objects.create(
                fact_id=f"extra-disp-{idx}",
                subject=f"species:{sid}",
                section=KnowledgeFact.Section.HOSTS,
                predicate="has_host",
                target=f"gbif:90{idx}",
                label=f"Quercus extra{idx}",
                group="Fagaceae",
                works=2,
                against=1,
                disputed=True,
                in_release=True,
            )

        with CaptureQueriesContext(connection) as scaled_queries:
            scaled_items = knowledge.conflicts("genus:Testus", [])
        self.assertGreater(len(scaled_items), len(base_items))
        self.assertEqual(len(scaled_queries), len(base_queries))


class GlanceOnlyOpenAndTaxonomyDetailsPlacementTests(KnowledgeCase):
    """At a glance is always above Taxonomy details and is the only collapsible open by default; DNA -> Genetic resources."""

    def setUp(self):
        super().setUp()
        self.load(small_release())

    def test_only_at_a_glance_is_open_and_taxonomy_details_always_sits_below_it(self):
        browser_html = self.client.get(reverse("taxonomy_browser")).content.decode()
        self.assertIn(
            '<details class="kg-collapsible" id="taxonomy-details-section" data-testid="taxonomy-details-collapsible">',
            browser_html,
        )
        self.assertNotIn('data-testid="taxonomy-details-collapsible" open', browser_html)
        self.assertNotIn('data-testid="synonyms-collapsible" open', browser_html)

        # Initial DOM shell order places #facts-section BEFORE #taxonomy-details-section BEFORE #synonyms-section
        self.assertLess(
            browser_html.index('id="facts-section"'),
            browser_html.index('id="taxonomy-details-section"'),
        )
        self.assertLess(
            browser_html.index('id="taxonomy-details-section"'),
            browser_html.index('id="synonyms-section"'),
        )

        # In the species facts panel, only Summary starts open; all other <details> start closed
        panel_html = self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1"}).content.decode()
        open_details = [
            tag for tag in re.findall(r"<details\b[^>]*>", panel_html) if re.search(r"\bopen\b", tag)
        ]
        self.assertEqual(len(open_details), 1)
        self.assertIn('data-testid="glance-collapsible"', open_details[0])
        self.assertIn('<span class="kg-collapsible-title">Summary</span>', panel_html)
        self.assertNotIn("At a glance", panel_html)

        # loadTaxonFacts rescues both collapsibles AFTER element (never before), places them after glance when present,
        # and prepends them to .kg when glance is absent
        js = (STATIC / "js" / "taxon_facts.js").read_text(encoding="utf-8")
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

    def test_genetic_resources_label_replaces_dna_records_across_ui_and_permissions(self):
        # Model choice keeps DB value "dna" while displaying "Genetic resources"
        self.assertEqual(KnowledgeFact.Section.DNA.value, "dna")
        self.assertEqual(KnowledgeFact.Section.DNA.label, "Genetic resources")

        # Permission switch label and description
        self.assertEqual(areas.LABELS[areas.FACTS_DNA], "Edit genetic resources")
        dna_switch = next(s for s in areas.SWITCHES if s.key == areas.FACTS_DNA)
        self.assertIn("GenBank/NCBI", dna_switch.description)

        # Species panel, fact card, and Taxonomy browser info modal use "Genetic resources" (never "DNA records")
        panel = self.page("T-1", panel=1)
        panel_html = panel.content.decode()
        self.assertIn("Genetic resources", panel_html)
        self.assertNotIn("DNA records", panel_html)
        self.assertIn(("dna", "Genetic resources", 1), panel.context["jump"])

        # Species without DNA facts reports "Genetic resources" in gaps
        no_dna_page = self.page("T-2", panel=1)
        self.assertIn("Genetic resources", no_dna_page.context["gaps"])
        self.assertNotIn("DNA records", no_dna_page.context["gaps"])

        # Fact card header uses get_section_display() -> "Genetic resources"
        card_html = self.client.get(reverse("fact_card", args=["dna:species:T-1:marker:COI"])).content.decode()
        self.assertIn("Genetic resources", card_html)
        self.assertNotIn("DNA records", card_html)

        # Search match reason for genetic resources fact
        search_res = self.client.get(reverse("taxonomy_search_all"), {"q": "COI"}).json()["results"]
        self.assertTrue(
            any(r["species_id"] == "T-1" and r["match_reason"] == "Genetic resource" for r in search_res)
        )

        # Taxonomy browser How it works dialog
        browser_html = self.client.get(reverse("taxonomy_browser")).content.decode()
        self.assertIn("genetic resources", browser_html)
        self.assertNotIn("DNA records", browser_html)
        self.assertIn("pathogens, parasites and predators, associated organisms", browser_html)
        self.assertNotIn("enemies &amp; other organisms", browser_html)

    def test_organisms_split_into_pathogens_parasites_predators_and_associated_organisms(self):
        # Model choice keeps DB value "organisms" with updated display label
        self.assertEqual(KnowledgeFact.Section.ORGANISMS.value, "organisms")
        self.assertEqual(KnowledgeFact.Section.ORGANISMS.label, "Pathogens, parasites and predators")
        self.assertEqual(areas.LABELS[areas.FACTS_ORGANISMS], "Edit pathogens, parasites and associates")
        self.assertEqual(dict(knowledge.SHARED)["enemies"], "Pathogens, parasites and predators")

        # Species without organism facts reports both split labels in gaps
        empty_page = self.page("T-2", panel=1)
        self.assertIn("Pathogens, parasites and predators", empty_page.context["gaps"])
        self.assertIn("Associated organisms", empty_page.context["gaps"])
        self.assertNotIn("enemies and other organisms", empty_page.context["gaps"])

        # Add one natural enemy, one associated organism, and one not_associated_with under S.ORGANISMS
        KnowledgeFact.objects.create(
            fact_id="org-enemy-1",
            subject="species:T-1",
            section=KnowledgeFact.Section.ORGANISMS,
            predicate="has_natural_enemy",
            target="gbif:301",
            label="Predatorius alpha (L.)",
            group="predatory beetles",
            aspect="predator",
            level="high",
            works=2,
            in_release=True,
        )
        KnowledgeFact.objects.create(
            fact_id="org-assoc-1",
            subject="species:T-1",
            section=KnowledgeFact.Section.ORGANISMS,
            predicate="has_associated_organism",
            target="gbif:302",
            label="Phoreticus beta (F.)",
            group="mites",
            aspect="phoretic (carried)",
            works=1,
            in_release=True,
        )
        KnowledgeFact.objects.create(
            fact_id="org-not-1",
            subject="species:T-1",
            section=KnowledgeFact.Section.ORGANISMS,
            predicate="not_associated_with",
            target="gbif:303",
            label="Symbiontus gamma",
            group="bacteria",
            aspect="not associated",
            works=1,
            in_release=True,
        )
        kt = KnowledgeTaxon.objects.get(pk="species:T-1")
        kt.glance["enemies"] = {"n": 1, "top": [["Predatorius alpha", "org-enemy-1"]], "kinds": ["predatory beetles"]}
        kt.save(update_fields=["glance"])

        page = self.page("T-1", panel=1)
        html = page.content.decode()
        self.assertNotIn("Enemies and other organisms", html)
        self.assertNotIn("Enemies and others", html)

        # Glance row uses "Pathogens, parasites and predators"
        glance_block = html[html.index('data-testid="glance-collapsible"'):html.index("</details>", html.index('data-testid="glance-collapsible"'))]
        self.assertIn("Pathogens, parasites and predators", glance_block)
        self.assertNotIn(">Enemies<", glance_block)

        # Dropdown 1: #kg-organisms contains only has_natural_enemy
        org_start = html.index('id="kg-organisms"')
        org_block = html[org_start:html.index("</details>", org_start)]
        self.assertIn("Pathogens, parasites and predators", org_block)
        self.assertIn("Predatorius alpha", org_block)
        self.assertNotIn("Phoreticus beta", org_block)
        self.assertNotIn("Symbiontus gamma", org_block)

        # Dropdown 2: #kg-associates contains has_associated_organism and not_associated_with
        assoc_start = html.index('id="kg-associates"')
        assoc_block = html[assoc_start:html.index("</details>", assoc_start)]
        self.assertIn("Associated organisms", assoc_block)
        self.assertIn("Phoreticus beta", assoc_block)
        self.assertIn("Symbiontus gamma", assoc_block)
        self.assertNotIn("Predatorius alpha", assoc_block)

        # Jump list contains both split entries
        self.assertIn(("organisms", "Pathogens, parasites and predators", 1), page.context["jump"])
        self.assertIn(("associates", "Associated organisms", 2), page.context["jump"])

        # Fact card labels reflect the split cleanly
        enemy_card = self.client.get(reverse("fact_card", args=["org-enemy-1"])).content.decode()
        self.assertIn("Pathogens, parasites and predators", enemy_card)
        assoc_card = self.client.get(reverse("fact_card", args=["org-assoc-1"])).content.decode()
        self.assertIn("Associated organisms", assoc_card)

        # Editors with FACTS_ORGANISMS get + Add and direct edit icons on BOTH dropdowns
        org_editor = User.objects.create_user("org_split_editor", password="pw")
        AreaGrant.objects.create(user=org_editor, area=areas.FACTS_ORGANISMS)
        self.client.force_login(org_editor)
        edit_html = self.page("T-1", panel=1, edit=1).content.decode()
        edit_org_start = edit_html.index('id="kg-organisms"')
        edit_org_block = edit_html[edit_org_start:edit_html.index("</details>", edit_org_start)]
        self.assertIn("predicate=has_natural_enemy", edit_org_block)
        self.assertIn('data-fact-edit="org-enemy-1"', edit_org_block)

        edit_assoc_start = edit_html.index('id="kg-associates"')
        edit_assoc_block = edit_html[edit_assoc_start:edit_html.index("</details>", edit_assoc_start)]
        self.assertIn("predicate=has_associated_organism", edit_assoc_block)
        self.assertIn('data-fact-edit="org-assoc-1"', edit_assoc_block)
        self.assertIn('data-fact-edit="org-not-1"', edit_assoc_block)
