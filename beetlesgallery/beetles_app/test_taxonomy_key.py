"""
Tests for Phase 1 of Issue #696: superuser-only text-only global bifurcating
identification Key under AI identification (/tools/key/).

Uses strictly synthetic fictional taxa and facts (never real KG counts or records).
"""
import ast
import json
from pathlib import Path
import re

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import (
    areas,
    knowledge_edits,
    knowledge_key_builder as builder,
    site_sections,
)
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    KnowledgeEdit,
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeKey,
    KnowledgeRelease,
    KnowledgeSource,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_taxon

User = get_user_model()
ROOT = Path(settings.BASE_DIR) / "beetlesgallery"


def _make_source(source_id="src:synth-1", citation="Synth Author (2025). Synthetic beetle monograph.", url="https://example.org/paper1"):
    obj, _ = KnowledgeSource.objects.get_or_create(
        source_id=source_id,
        defaults={"citation": citation, "year": 2025, "url": url, "kind": "paper"},
    )
    return obj


def _make_fact(
    fact_id,
    subject,
    *,
    section="traits",
    predicate="has_character_state",
    target="",
    label="",
    group="frons",
    region="head",
    aspect="curvature",
    sex="",
    level="medium",
    works=1,
    disputed=False,
    in_release=True,
    couplet_where="",
    source=None,
):
    fact = KnowledgeFact.objects.create(
        fact_id=fact_id,
        subject=subject,
        section=section,
        predicate=predicate,
        target=target or f"{group}.{aspect}".replace(" ", "_"),
        label=label,
        group=group,
        region=region,
        aspect=aspect,
        sex=sex,
        statement=f"{subject} {group} {aspect}: {label}",
        level=level,
        works=works,
        disputed=disputed,
        in_release=in_release,
    )
    if source is not None or couplet_where:
        src = source or _make_source()
        KnowledgeEvidence.objects.create(
            fact=fact,
            source=src,
            supports=True,
            url=src.url,
            year=src.year,
            where=couplet_where,
        )
    return fact


class KeyAccessAndNavTests(PageBehaviourCase):
    """Strict superuser-only gating for /tools/key/ and the AI section Key tab."""

    def setUp(self):
        super().setUp()
        builder.clear_key_cache()
        self.key_url = reverse("ai_key")
        self.step_url = reverse("ai_key_step")
        self.tree_url = reverse("ai_key_tree")

    def test_key_tab_lives_under_ai_section_for_superusers_only(self):
        ai_section = site_sections.BY_KEY["ai"]
        tax_section = site_sections.BY_KEY["taxonomy"]

        # Key tab is in AI identification, NOT in Taxonomy
        self.assertIn("key", [t.key for t in ai_section.tabs])
        self.assertNotIn("key", [t.key for t in tax_section.tabs])

        # Hidden from anonymous, basic, staff, and area-granted users
        AreaGrant.objects.create(user=self.user, area=areas.PREDICTIONS)
        AreaGrant.objects.create(user=self.user, area=areas.TAXONOMY_BROWSE)
        AreaGrant.objects.create(user=self.user, area=areas.FACTS)
        for non_su in (AnonymousUser(), self.user, self.staff):
            keys = [t.key for t in site_sections.visible_tabs(ai_section, non_su)]
            self.assertNotIn("key", keys)

        # Visible to superuser between Identify and Data
        su_keys = [t.key for t in site_sections.visible_tabs(ai_section, self.superuser)]
        self.assertEqual(su_keys, ["identify", "key", "predictions"])

    def test_anonymous_visitors_redirect_to_login(self):
        for resp in (
            self.client.get(self.key_url),
            self.client.post(self.step_url, data="{}", content_type="application/json"),
            self.client.get(self.tree_url),
            self.client.post(self.tree_url, data="{}", content_type="application/json"),
        ):
            self.assertRedirectsToLogin(resp)

    def test_non_superusers_are_refused_with_403(self):
        AreaGrant.objects.create(user=self.user, area=areas.PREDICTIONS)
        AreaGrant.objects.create(user=self.user, area=areas.FACTS)
        for actor in (self.user, self.staff):
            self.client.force_login(actor)
            page = self.client.get(self.key_url)
            self.assertEqual(page.status_code, 403)
            self.assertContains(page, 'data-testid="needs-access"', status_code=403)
            self.assertNotContains(page, "Ask for more access", status_code=403)

            step = self.client.post(self.step_url, data="{}", content_type="application/json")
            self.assertEqual(step.status_code, 403)
            self.assertIn("error", step.json())

            tree_get = self.client.get(self.tree_url)
            self.assertEqual(tree_get.status_code, 403)
            tree_post = self.client.post(self.tree_url, data="{}", content_type="application/json")
            self.assertEqual(tree_post.status_code, 403)

    def test_superuser_opens_key_page_and_sees_ai_tab_strip(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(self.key_url)
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn('data-testid="tab-ai-key"', html)
        self.assertIn('data-testid="taxonomy-key-page"', html)
        self.assertIn('data-testid="tk-info-btn"', html)
        self.assertIn('data-testid="tk-info-dialog"', html)
        for phase in ("Phase 1", "Phase 2", "Phase 3", "Phase 4"):
            self.assertIn(phase, html)

    def test_legacy_ai_key_area_grant_does_not_open_key_for_non_superuser(self):
        ai_section = site_sections.BY_KEY["ai"]
        self.assertNotIn("ai_key", areas.BY_KEY)
        self.assertNotIn("ai_key", areas.requestable())

        AreaGrant.objects.create(user=self.user, area="ai_key", allowed=True, granted_by=self.superuser)
        AreaGrant.objects.create(user=self.staff, area="ai_key", allowed=True, granted_by=self.superuser)
        for non_su in (User.objects.get(pk=self.user.pk), User.objects.get(pk=self.staff.pk)):
            self.assertEqual([t.key for t in site_sections.visible_tabs(ai_section, non_su)], ["identify"])
            self.client.force_login(non_su)
            classify_html = self.client.get(reverse("tool_classify")).content.decode("utf-8")
            self.assertNotIn('data-testid="tab-ai-key"', classify_html)
            self.assertNotIn('data-testid="sidenav-tab-ai-key"', classify_html)
            self.assertEqual(self.client.get(self.key_url).status_code, 403)
            self.assertEqual(self.client.post(self.step_url, data="{}", content_type="application/json").status_code, 403)
            self.assertEqual(self.client.get(self.tree_url).status_code, 403)

        self.client.force_login(self.superuser)
        self.assertEqual([t.key for t in site_sections.visible_tabs(ai_section, self.superuser)], ["identify", "key", "predictions"])
        self.assertEqual(self.client.get(self.key_url).status_code, 200)
        self.assertEqual(self.client.post(self.step_url, data="{}", content_type="application/json").status_code, 200)
        self.assertEqual(self.client.get(self.tree_url).status_code, 200)


class KeyBuilderEngineTests(PageBehaviourCase):
    """Core bifurcating split math, provenance weighting, edits overlay, and biological guardrails."""

    def setUp(self):
        super().setUp()
        builder.clear_key_cache()
        KnowledgeRelease.objects.create(version="v0.0-synth")
        self.sp_a = make_taxon(
            valid_species_id="SYN-1",
            scientific_name="Fictivus alpha",
            genus="Fictivus",
            tribe="Fictivini",
            subfamily="Fictivinae",
        )
        self.sp_b = make_taxon(
            valid_species_id="SYN-2",
            scientific_name="Fictivus beta",
            genus="Fictivus",
            tribe="Fictivini",
            subfamily="Fictivinae",
        )
        self.sp_c = make_taxon(
            valid_species_id="SYN-3",
            scientific_name="Fictivus gamma",
            genus="Fictivus",
            tribe="Fictivini",
            subfamily="Fictivinae",
        )
        self.sp_d = make_taxon(
            valid_species_id="SYN-4",
            scientific_name="Fictivus delta",
            genus="Fictivus",
            tribe="Fictivini",
            subfamily="Fictivinae",
        )

    def test_numeric_interval_and_comparison_parsers(self):
        self.assertEqual(builder.parse_numeric_interval("3"), (3.0, 3.0, ""))
        self.assertEqual(builder.parse_numeric_interval("1.5-2.0"), (1.5, 2.0, ""))
        self.assertEqual(builder.parse_numeric_interval("2–4 mm"), (2.0, 4.0, "mm"))
        self.assertEqual(builder.parse_numeric_interval("2,5 mm"), (2.5, 2.5, "mm"))
        self.assertEqual(builder.parse_numeric_interval("~3.2 to 3.8 mm"), (3.2, 3.8, "mm"))
        self.assertIsNone(builder.parse_numeric_interval("absent"))

        c1 = builder.parse_comparison("pronotum length > pronotum width", group="pronotum")
        c2 = builder.parse_comparison("pronotum width > pronotum length", group="pronotum")
        self.assertEqual(c1[0], c2[0])
        self.assertNotEqual(c1[2], c2[2])

    def test_categorical_split_and_polymorphic_overlap_preservation(self):
        # alpha=concave, beta=convex, gamma=concave+convex (polymorphic), delta=flat
        _make_fact("k1", "species:SYN-1", label="concave", group="frons", region="head", aspect="curvature")
        _make_fact("k2", "species:SYN-2", label="convex", group="frons", region="head", aspect="curvature")
        _make_fact("k3a", "species:SYN-3", label="concave", group="frons", region="head", aspect="curvature")
        _make_fact("k3b", "species:SYN-3", label="convex", group="frons", region="head", aspect="curvature")
        _make_fact("k4", "species:SYN-4", label="flat", group="frons", region="head", aspect="curvature")

        res = builder.evaluate_step(scope="genus:Fictivus")
        couplet = res["couplet"]
        self.assertIsNotNone(couplet)
        self.assertEqual(couplet["char_id"], "state:frons|curvature")

        # Choose lead containing 'concave'; polymorphic gamma must stay in that branch
        lead_a = couplet["lead_a"]
        lead_b = couplet["lead_b"]
        chosen = lead_a if "concave" in lead_a["states"] else lead_b
        other = lead_b if chosen is lead_a else lead_a

        after_chosen = builder.evaluate_step(
            scope="genus:Fictivus",
            path=[{"char_id": couplet["char_id"], "branch": "a", "lead": {"kind": "categorical", "states": chosen["states"]}}],
        )
        chosen_ids = {c["species_id"] for c in after_chosen["candidates"]}
        self.assertIn("SYN-1", chosen_ids)
        self.assertIn("SYN-3", chosen_ids)

        # If convex is in the other lead, polymorphic gamma also remains in the other lead
        if "convex" in other["states"]:
            after_other = builder.evaluate_step(
                scope="genus:Fictivus",
                path=[{"char_id": couplet["char_id"], "branch": "b", "lead": {"kind": "categorical", "states": other["states"]}}],
            )
            other_ids = {c["species_id"] for c in after_other["candidates"]}
            self.assertIn("SYN-2", other_ids)
            self.assertIn("SYN-3", other_ids)

    def test_numeric_measurement_and_character_value_thresholds_preserve_spanning_intervals(self):
        # Measurements: alpha 1.5-2.0 mm, beta 3.0-3.5 mm, gamma 1.8-3.2 mm (spans midpoint!)
        _make_fact("m1", "species:SYN-1", section="size", predicate="has_measurement", label="1.5-2.0 mm", group="", region="", aspect="body length")
        _make_fact("m2", "species:SYN-2", section="size", predicate="has_measurement", label="3.0-3.5 mm", group="", region="", aspect="body length")
        _make_fact("m3", "species:SYN-3", section="size", predicate="has_measurement", label="1.8-3.2 mm", group="", region="", aspect="body length")
        # Character value: funicle segments (integer counts)
        _make_fact("v1", "species:SYN-1", section="traits", predicate="has_character_value", label="3", group="antenna", region="antenna", aspect="funicle segments")
        _make_fact("v2", "species:SYN-2", section="traits", predicate="has_character_value", label="5", group="antenna", region="antenna", aspect="funicle segments")

        matrix = builder.build_scope_matrix(scope="genus:Fictivus")
        size_char = matrix.char_by_id["size:body length"]
        split = builder._numeric_split(size_char, set(range(matrix.n_species)))
        self.assertIsNotNone(split)
        self.assertEqual(split["both_count"], 1)  # gamma spans threshold
        self.assertEqual(split["lead_a"]["only_count"], 1)
        self.assertEqual(split["lead_b"]["only_count"], 1)

        # Stepping on <= threshold keeps alpha + gamma; stepping on > threshold keeps beta + gamma
        t = split["threshold"]
        step_le = builder.evaluate_step(
            scope="genus:Fictivus",
            path=[{"char_id": "size:body length", "branch": "a", "lead": {"kind": "numeric", "op": "le", "threshold": t}}],
        )
        step_gt = builder.evaluate_step(
            scope="genus:Fictivus",
            path=[{"char_id": "size:body length", "branch": "b", "lead": {"kind": "numeric", "op": "gt", "threshold": t}}],
        )
        self.assertEqual({c["species_id"] for c in step_le["candidates"]}, {"SYN-1", "SYN-3"})
        self.assertEqual({c["species_id"] for c in step_gt["candidates"]}, {"SYN-2", "SYN-3"})

        val_char = matrix.char_by_id["val:antenna|funicle segments"]
        val_split = builder._numeric_split(val_char, set(range(matrix.n_species)))
        self.assertIsNotNone(val_split)
        self.assertEqual(val_split["lead_a"]["label"], "<= 3")
        self.assertEqual(val_split["lead_b"]["label"], "> 3")

    def test_comparative_trait_split(self):
        _make_fact("cmp1", "species:SYN-1", predicate="has_comparison", label="pronotum length > pronotum width", group="pronotum", region="thorax", aspect="comparison")
        _make_fact("cmp2", "species:SYN-2", predicate="has_comparison", label="pronotum width > pronotum length", group="pronotum", region="thorax", aspect="comparison")

        res = builder.evaluate_step(scope="genus:Fictivus")
        self.assertIsNotNone(res["couplet"])
        self.assertTrue(res["couplet"]["char_id"].startswith("cmp:"))
        self.assertEqual(res["couplet"]["lead_a"]["count"], 1)
        self.assertEqual(res["couplet"]["lead_b"]["count"], 1)

    def test_strict_match_vs_include_unrecorded(self):
        # alpha and beta have frons curvature; gamma only has pronotum colour (unrecorded for frons)
        _make_fact("u1", "species:SYN-1", label="concave", group="frons", region="head", aspect="curvature", works=3, level="high")
        _make_fact("u2", "species:SYN-2", label="convex", group="frons", region="head", aspect="curvature", works=3, level="high")
        _make_fact("u3", "species:SYN-3", label="black", group="pronotum", region="thorax", aspect="colour", works=1, level="low")

        root = builder.evaluate_step(scope="genus:Fictivus", include_unrecorded=False)
        self.assertEqual(root["couplet"]["char_id"], "state:frons|curvature")
        self.assertEqual(root["couplet"]["unrecorded_count"], 1)

        path = [{"char_id": "state:frons|curvature", "branch": "a", "lead": {"kind": "categorical", "states": ["concave"]}}]
        strict = builder.evaluate_step(scope="genus:Fictivus", include_unrecorded=False, path=path)
        cautious = builder.evaluate_step(scope="genus:Fictivus", include_unrecorded=True, path=path)

        self.assertEqual({c["species_id"] for c in strict["candidates"]}, {"SYN-1"})
        self.assertEqual({c["species_id"] for c in cautious["candidates"]}, {"SYN-1", "SYN-3"})

    def test_key_couplet_provenance_boost_and_keys_only_filter(self):
        src_key = _make_source("src:key-1", "Synth Key (2024). Key to Fictivus.", "https://example.org/key")
        src_desc = _make_source("src:desc-1", "Synth Desc (2023). Notes on Fictivus.", "https://example.org/desc")

        # Two equally balanced traits, but elytra declivity is backed by a published key couplet
        _make_fact("p1", "species:SYN-1", label="smooth", group="pronotum", region="thorax", aspect="surface", source=src_desc)
        _make_fact("p2", "species:SYN-2", label="rugose", group="pronotum", region="thorax", aspect="surface", source=src_desc)
        _make_fact("p3", "species:SYN-1", label="steep", group="elytral declivity", region="elytra", aspect="slope", source=src_key, couplet_where="couplet 4a")
        _make_fact("p4", "species:SYN-2", label="gradual", group="elytral declivity", region="elytra", aspect="slope", source=src_key, couplet_where="couplet 4b")

        all_mode = builder.evaluate_step(scope="genus:Fictivus", source_mode="all")
        self.assertEqual(all_mode["couplet"]["char_id"], "state:elytral declivity|slope")
        self.assertTrue(all_mode["couplet"]["key_backed"])
        self.assertEqual(all_mode["diagnostics"]["total_characters"], 2)

        keys_only = builder.evaluate_step(scope="genus:Fictivus", source_mode="keys_only")
        self.assertEqual(keys_only["couplet"]["char_id"], "state:elytral declivity|slope")
        self.assertEqual(keys_only["diagnostics"]["total_characters"], 1)

    def test_external_visibility_beats_internal_genitalia(self):
        # Internal genitalia covers all 4 species equally, visible frons covers all 4 equally -> visible must win
        for sp_id, g_state, f_state in (
            ("SYN-1", "bifid", "concave"),
            ("SYN-2", "bifid", "concave"),
            ("SYN-3", "simple", "convex"),
            ("SYN-4", "simple", "convex"),
        ):
            _make_fact(f"gen-{sp_id}", f"species:{sp_id}", label=g_state, group="aedeagus", region="genitalia", aspect="shape")
            _make_fact(f"vis-{sp_id}", f"species:{sp_id}", label=f_state, group="frons", region="head", aspect="curvature")

        res = builder.evaluate_step(scope="genus:Fictivus")
        self.assertEqual(res["couplet"]["char_id"], "state:frons|curvature")
        self.assertTrue(res["couplet"]["is_visible"])

    def test_sex_filtering(self):
        # Unsexed trait + female-only trait + male-only trait
        _make_fact("sx1", "species:SYN-1", label="concave", group="frons", region="head", aspect="curvature", sex="female")
        _make_fact("sx2", "species:SYN-2", label="convex", group="frons", region="head", aspect="curvature", sex="female")
        _make_fact("sx3", "species:SYN-1", label="armed", group="elytral declivity", region="elytra", aspect="armature", sex="male")
        _make_fact("sx4", "species:SYN-2", label="unarmed", group="elytral declivity", region="elytra", aspect="armature", sex="male")

        female_res = builder.evaluate_step(scope="genus:Fictivus", sex="female")
        self.assertEqual(female_res["couplet"]["char_id"], "state:frons|curvature")
        self.assertEqual(female_res["diagnostics"]["total_characters"], 1)

        male_res = builder.evaluate_step(scope="genus:Fictivus", sex="male")
        self.assertEqual(male_res["couplet"]["char_id"], "state:elytral declivity|armature")
        self.assertEqual(male_res["diagnostics"]["total_characters"], 1)

    def test_disputed_and_doubted_ignored_when_clean_alternatives_exist(self):
        # Doubted/disputed trait covers all 4 species; clean trait covers alpha & beta
        _make_fact("d1", "species:SYN-1", label="red", group="body", region="body", aspect="colour", disputed=True)
        _make_fact("d2", "species:SYN-2", label="blue", group="body", region="body", aspect="colour", level="doubted")
        _make_fact("c1", "species:SYN-1", label="smooth", group="pronotum", region="thorax", aspect="surface", level="high")
        _make_fact("c2", "species:SYN-2", label="granulate", group="pronotum", region="thorax", aspect="surface", level="high")

        res = builder.evaluate_step(scope="genus:Fictivus")
        self.assertEqual(res["couplet"]["char_id"], "state:pronotum|surface")
        self.assertFalse(res["couplet"]["uses_doubted"])

    def test_no_downward_genus_inheritance(self):
        # Genus-level facts must NEVER appear on species in the key
        _make_fact("g-only-1", "genus:Fictivus", label="concave", group="frons", region="head", aspect="curvature")
        _make_fact("g-only-2", "genus:Fictivus", label="convex", group="frons", region="head", aspect="curvature")

        res = builder.evaluate_step(scope="genus:Fictivus")
        self.assertEqual(res["remaining_count"], 0)
        self.assertIsNone(res["couplet"])

    def test_live_accepted_knowledge_edits_overlay_into_key(self):
        f1 = _make_fact("ed1", "species:SYN-1", label="flat", group="frons", region="head", aspect="curvature")
        f2 = _make_fact("ed2", "species:SYN-2", label="flat", group="frons", region="head", aspect="curvature")

        # Initially both are 'flat', so no split exists
        before = builder.evaluate_step(scope="genus:Fictivus")
        self.assertIsNone(before["couplet"])

        # Accepted correction changes SYN-1 to 'concave' -> split now separates SYN-1 and SYN-2
        KnowledgeEdit.objects.create(
            kind=KnowledgeEdit.Kind.CORRECT,
            status=KnowledgeEdit.Status.ACCEPTED,
            fact=f1,
            subject="species:SYN-1",
            name="Fictivus alpha",
            predicate="has_character_state",
            before={"label": "flat"},
            after={"label": "concave"},
            user=self.superuser,
            decided_by=self.superuser,
        )
        builder.clear_key_cache()
        after_correct = builder.evaluate_step(scope="genus:Fictivus")
        self.assertIsNotNone(after_correct["couplet"])
        self.assertEqual(after_correct["couplet"]["char_id"], "state:frons|curvature")

        # Accepted removal drops f2 -> no split remains
        KnowledgeEdit.objects.create(
            kind=KnowledgeEdit.Kind.REMOVE,
            status=KnowledgeEdit.Status.ACCEPTED,
            fact=f2,
            subject="species:SYN-2",
            name="Fictivus beta",
            predicate="has_character_state",
            before={"label": "flat"},
            user=self.superuser,
            decided_by=self.superuser,
        )
        builder.clear_key_cache()
        after_remove = builder.evaluate_step(scope="genus:Fictivus")
        self.assertIsNone(after_remove["couplet"])
        self.assertEqual(after_remove["remaining_count"], 1)

    def test_candidate_subjects_subset_supports_phase4_ai_handoff(self):
        for sp_id, state in (("SYN-1", "concave"), ("SYN-2", "convex"), ("SYN-3", "flat"), ("SYN-4", "impressed")):
            _make_fact(f"h-{sp_id}", f"species:{sp_id}", label=state, group="frons", region="head", aspect="curvature")

        step_sub = builder.evaluate_step(candidate_subjects=["species:SYN-1", "SYN-2"])
        self.assertEqual(step_sub["remaining_count"], 2)
        self.assertEqual({c["species_id"] for c in step_sub["candidates"]}, {"SYN-1", "SYN-2"})

        tree_sub = builder.build_tree(candidate_subjects=["species:SYN-1", "species:SYN-2"])
        self.assertEqual(tree_sub["diagnostics"]["initial_pool_count"], 2)
        self.assertEqual(tree_sub["diagnostics"]["uniquely_separated"], 2)
        self.assertEqual(tree_sub["diagnostics"]["couplet_count"], 1)


class KeyTreeAndViewsTests(PageBehaviourCase):
    """End-to-end view JSON responses, full bracketed tree diagnostics, glossary, and empty states."""

    def setUp(self):
        super().setUp()
        builder.clear_key_cache()
        KnowledgeRelease.objects.create(version="v0.0-synth")
        self.sp1 = make_taxon(
            valid_species_id="TKEY-1",
            scientific_name="Exemplus unus",
            scientific_name_authority="Synth, 2020",
            genus="Exemplus",
            tribe="Exemplini",
            subfamily="Exemplinae",
        )
        self.sp2 = make_taxon(
            valid_species_id="TKEY-2",
            scientific_name="Exemplus duo",
            scientific_name_authority="Synth, 2021",
            genus="Exemplus",
            tribe="Exemplini",
            subfamily="Exemplinae",
        )
        self.sp3 = make_taxon(
            valid_species_id="TKEY-3",
            scientific_name="Exemplus tres",
            scientific_name_authority="Synth, 2022",
            genus="Exemplus",
            tribe="Exemplini",
            subfamily="Exemplinae",
        )
        self.sp4 = make_taxon(
            valid_species_id="TKEY-4",
            scientific_name="Exemplus quattuor",
            scientific_name_authority="Synth, 2023",
            genus="Exemplus",
            tribe="Exemplini",
            subfamily="Exemplinae",
        )
        self.client.force_login(self.superuser)

    def _seed_separable_genus(self):
        src = _make_source("src:monograph", "Synth, A. (2024). Key to Exemplus.", "https://example.org/exemplus")
        # Trait 1 separates {1,2} vs {3,4}
        _make_fact("tf1", "species:TKEY-1", label="concave", group="frons", region="head", aspect="curvature", source=src, couplet_where="couplet 1a")
        _make_fact("tf2", "species:TKEY-2", label="concave", group="frons", region="head", aspect="curvature", source=src, couplet_where="couplet 1a")
        _make_fact("tf3", "species:TKEY-3", label="convex", group="frons", region="head", aspect="curvature", source=src, couplet_where="couplet 1b")
        _make_fact("tf4", "species:TKEY-4", label="convex", group="frons", region="head", aspect="curvature", source=src, couplet_where="couplet 1b")
        # Trait 2 separates 1 vs 2 (3 & 4 share identical state -> unresolved cluster of 2!)
        _make_fact("ts1", "species:TKEY-1", section="size", predicate="has_measurement", label="1.8 mm", group="", region="", aspect="body length", source=src)
        _make_fact("ts2", "species:TKEY-2", section="size", predicate="has_measurement", label="3.4 mm", group="", region="", aspect="body length", source=src)
        _make_fact("ts3", "species:TKEY-3", section="size", predicate="has_measurement", label="2.5 mm", group="", region="", aspect="body length", source=src)
        _make_fact("ts4", "species:TKEY-4", section="size", predicate="has_measurement", label="2.5 mm", group="", region="", aspect="body length", source=src)

        KnowledgeKey.objects.create(
            subject="species:TKEY-1",
            title="Key to species of Exemplus",
            year=2024,
            citation="Synth, A. (2024).",
            url="https://example.org/key-exemplus",
            complete=True,
        )

    def test_step_endpoint_narrows_to_single_species_with_provenance_and_glossary(self):
        self._seed_separable_genus()
        step_url = reverse("ai_key_step")

        r0 = self.client.post(step_url, data=json.dumps({"scope": "genus:Exemplus"}), content_type="application/json")
        self.assertEqual(r0.status_code, 200)
        d0 = r0.json()
        self.assertEqual(d0["remaining_count"], 4)
        self.assertEqual(d0["couplet"]["char_id"], "state:frons|curvature")
        glossary_terms = {g["term"] for g in d0["couplet"]["glossary"]}
        self.assertIn("Frons", glossary_terms)
        self.assertIn("Concave", glossary_terms)

        # Pick 'concave' -> narrows to TKEY-1 and TKEY-2, next couplet is Body length
        step1 = {"char_id": "state:frons|curvature", "branch": "a", "lead": {"kind": "categorical", "states": ["concave"]}}
        r1 = self.client.post(
            step_url,
            data=json.dumps({"scope": "genus:Exemplus", "path": [step1]}),
            content_type="application/json",
        )
        self.assertEqual(r1.status_code, 200)
        d1 = r1.json()
        self.assertEqual(d1["remaining_count"], 2)
        self.assertEqual(d1["couplet"]["char_id"], "size:body length")

        # Pick Lead A (<= threshold) -> uniquely identifies Exemplus unus with provenance & published key
        lead_a = d1["couplet"]["lead_a"]
        step2 = {
            "char_id": "size:body length",
            "branch": "a",
            "lead": {"kind": "numeric", "op": lead_a["op"], "threshold": lead_a["threshold"]},
        }
        r2 = self.client.post(
            step_url,
            data=json.dumps({"scope": "genus:Exemplus", "path": [step1, step2]}),
            content_type="application/json",
        )
        self.assertEqual(r2.status_code, 200)
        d2 = r2.json()
        self.assertTrue(d2["is_terminal"])
        self.assertEqual(d2["remaining_count"], 1)
        self.assertEqual(len(d2["terminal_details"]), 1)
        det = d2["terminal_details"][0]
        self.assertEqual(det["species_id"], "TKEY-1")
        self.assertEqual(len(det["matched_traits"]), 2)
        self.assertEqual(det["matched_traits"][0]["sources"][0]["url"], "https://example.org/exemplus")
        self.assertEqual(det["published_keys"][0]["title"], "Key to species of Exemplus")
        self.assertTrue(det["published_keys"][0]["complete"])

    def test_skip_and_preferred_character_selection(self):
        self._seed_separable_genus()
        step_url = reverse("ai_key_step")

        # Skip frons curvature -> switches to body length
        r_skip = self.client.post(
            step_url,
            data=json.dumps({"scope": "genus:Exemplus", "skipped": ["state:frons|curvature"]}),
            content_type="application/json",
        )
        self.assertEqual(r_skip.status_code, 200)
        self.assertEqual(r_skip.json()["couplet"]["char_id"], "size:body length")

        # Explicitly prefer body length while frons curvature moves into alternatives
        r_pref = self.client.post(
            step_url,
            data=json.dumps({"scope": "genus:Exemplus", "preferred_char": "size:body length"}),
            content_type="application/json",
        )
        self.assertEqual(r_pref.status_code, 200)
        payload = r_pref.json()
        self.assertEqual(payload["couplet"]["char_id"], "size:body length")
        self.assertIn("state:frons|curvature", [a["char_id"] for a in payload["alternatives"]])

    def test_full_tree_endpoint_handles_leaves_clusters_and_cap(self):
        self._seed_separable_genus()
        tree_url = reverse("ai_key_tree")

        resp = self.client.get(tree_url, {"scope": "genus:Exemplus"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertFalse(data["too_large"])
        self.assertFalse(data["empty"])
        self.assertEqual(data["diagnostics"]["total_scope_species"], 4)
        self.assertEqual(data["diagnostics"]["species_with_traits"], 4)
        self.assertEqual(data["diagnostics"]["uniquely_separated"], 2)  # TKEY-1 and TKEY-2
        self.assertEqual(data["diagnostics"]["unresolved_clusters"], 1)  # {TKEY-3, TKEY-4}
        self.assertEqual(data["diagnostics"]["couplet_count"], 2)
        self.assertIn("1a.", data["plain_text"])
        self.assertIn("Exemplus unus", data["plain_text"])
        self.assertEqual(data["diagnostics"]["published_keys"][0]["title"], "Key to species of Exemplus")

        # Verify cap behavior directly via build_tree(max_species=2)
        capped = builder.build_tree(scope="genus:Exemplus", max_species=2)
        self.assertTrue(capped["too_large"])
        self.assertEqual(capped["couplets"], [])

    def test_empty_kg_and_invalid_json_handled_gracefully(self):
        step_url = reverse("ai_key_step")
        tree_url = reverse("ai_key_tree")

        # Empty trait set returns 200 with remaining_count=0 and empty=True
        r_step = self.client.post(step_url, data=json.dumps({"scope": "genus:Exemplus"}), content_type="application/json")
        self.assertEqual(r_step.status_code, 200)
        self.assertEqual(r_step.json()["remaining_count"], 0)
        self.assertIsNone(r_step.json()["couplet"])

        r_tree = self.client.get(tree_url, {"scope": "genus:Exemplus"})
        self.assertEqual(r_tree.status_code, 200)
        self.assertTrue(r_tree.json()["empty"])

        # Invalid JSON body returns 400
        bad = self.client.post(step_url, data="{not json", content_type="application/json")
        self.assertEqual(bad.status_code, 400)
        bad_arr = self.client.post(tree_url, data="[1, 2]", content_type="application/json")
        self.assertEqual(bad_arr.status_code, 400)


class KeyTemplateAndThemeTests(SimpleTestCase):
    """Verify design_theme.md rules: zero em-dashes/spaced dashes, compiled CSS only, icons & info modal."""

    def test_zero_em_dashes_or_spaced_dashes_in_key_ui_files(self):
        tpl = (ROOT / "templates" / "beetles" / "taxonomy_key.html").read_text(encoding="utf-8")
        self.assertNotIn("\u2014", tpl)
        self.assertNotIn("&mdash;", tpl)
        self.assertNotIn(" - ", tpl)
        self.assertNotIn(" \u2013 ", tpl)

        js = (ROOT / "static" / "js" / "taxonomy_key.js").read_text(encoding="utf-8")
        self.assertNotIn("\u2014", js)
        self.assertNotIn("&mdash;", js)
        for match in re.finditer(r'"([^"]*)"|\'([^\']*)\'', js):
            literal = match.group(1) if match.group(1) is not None else match.group(2)
            self.assertNotIn(" - ", literal, f"Spaced hyphen in JS string: {literal!r}")
            self.assertNotIn(" \u2013 ", literal, f"Spaced en-dash in JS string: {literal!r}")

        for py_name in ("knowledge_key_views.py", "knowledge_key_builder.py"):
            src = (ROOT / "beetles_app" / py_name).read_text(encoding="utf-8")
            self.assertNotIn("\u2014", src, py_name)
            self.assertNotIn("&mdash;", src, py_name)
            for node in ast.walk(ast.parse(src)):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    self.assertNotIn(" - ", node.value, f"Spaced hyphen in {py_name}: {node.value!r}")
                    self.assertNotIn(" \u2013 ", node.value, f"Spaced en-dash in {py_name}: {node.value!r}")

    def test_template_uses_only_compiled_or_dedicated_css_and_no_forbidden_patterns(self):
        tpl = (ROOT / "templates" / "beetles" / "taxonomy_key.html").read_text(encoding="utf-8")
        style_css = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")
        key_css = (ROOT / "static" / "css" / "taxonomy_key.css").read_text(encoding="utf-8")
        combined_css = style_css + "\n" + key_css

        self.assertNotIn("<svg", tpl)
        self.assertNotIn("back_link.html", tpl)
        self.assertNotIn("&larr;", tpl)
        self.assertNotIn("\u2190", tpl)
        self.assertNotIn("outline-none", tpl)
        self.assertNotIn("outline-hidden", tpl)
        self.assertNotIn("focus:ring", tpl)

        # Verify every literal class token in the template exists in compiled style.css or taxonomy_key.css
        class_attrs = re.findall(r'class="([^"]+)"', tpl)
        tokens = set()
        for attr in class_attrs:
            cleaned = re.sub(r"\{%.*?%\}", " ", attr)
            cleaned = re.sub(r"\{\{.*?\}\}", " ", cleaned)
            for tok in cleaned.split():
                if tok.startswith("fi-rr-"):
                    continue
                tokens.add(tok)
        missing = [tok for tok in sorted(tokens) if f".{tok}" not in combined_css]
        self.assertEqual(missing, [], f"Uncompiled CSS classes found in taxonomy_key.html: {missing}")

    def test_knowledge_edits_put_on_is_importable(self):
        self.assertTrue(callable(knowledge_edits.put_on))
