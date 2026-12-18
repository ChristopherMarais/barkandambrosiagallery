"""
Tests for the Hybrid Matrix + Error-Tolerant Bayesian Identification Key:
  1. Formal ``not X`` negation semantics (never producing tautologies like ``"convex or not convex"``).
  2. Soft Bayesian scoring, conflict recovery, suspected conflict highlighting, and confirming questions.
  3. Open-set / novel species detection (``unusual_combination`` / ``novelty_alert``).
  4. Seamless Matrix Filter + Guided Bifurcating step integration.
  5. Minimalist clutter-free UI and theme guardrails.

Uses strictly synthetic fictional taxa and facts (never real KG data or counts).
"""
import ast
import json
from pathlib import Path
import re

from django.conf import settings
from django.urls import reverse

from beetlesgallery.beetles_app import knowledge_key_builder as builder
from beetlesgallery.beetles_app.models import (
    KnowledgeFact,
    KnowledgeRelease,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_taxon

ROOT = Path(settings.BASE_DIR) / "beetlesgallery"


def _add_fact(
    fact_id,
    subject,
    *,
    section="traits",
    predicate="has_character_state",
    label="",
    group="frons",
    region="head",
    aspect="curvature",
    level="high",
    works=2,
):
    return KnowledgeFact.objects.create(
        fact_id=fact_id,
        subject=subject,
        section=section,
        predicate=predicate,
        target=f"{group}.{aspect}".replace(" ", "_"),
        label=label,
        group=group,
        region=region,
        aspect=aspect,
        statement=f"{subject} {group} {aspect}: {label}",
        level=level,
        works=works,
        in_release=True,
    )


class FormalNegationSemanticsTests(PageBehaviourCase):
    """Verify formal exclusion semantics so positive X and ``not X`` never land in the same lead."""

    def setUp(self):
        super().setUp()
        builder.clear_key_cache()
        KnowledgeRelease.objects.create(version="v0.0-synth-neg")
        self.taxa = {}
        for idx, ep in enumerate(("alpha", "beta", "gamma", "delta", "epsilon", "zeta"), start=1):
            sp_id = f"NEG-{idx}"
            self.taxa[sp_id] = make_taxon(
                valid_species_id=sp_id,
                scientific_name=f"Negativus {ep}",
                genus="Negativus",
                tribe="Negativini",
                subfamily="Negativinae",
            )

    def test_negation_parser_handles_not_without_lacking_no_and_non_prefixes(self):
        pos = {"convex", "spines", "contiguous", "setae", "granules", "carina", "with teeth", "yes"}
        self.assertEqual(builder.parse_negated_state("not convex", pos), (True, "convex"))
        self.assertEqual(builder.parse_negated_state("not impressed", set()), (True, "impressed"))
        self.assertEqual(builder.parse_negated_state("without spines", pos), (True, "spines"))
        self.assertEqual(builder.parse_negated_state("without a carina", pos), (True, "carina"))
        self.assertEqual(builder.parse_negated_state("without teeth", pos), (True, "with teeth"))
        self.assertEqual(builder.parse_negated_state("lacking setae", pos), (True, "setae"))
        self.assertEqual(builder.parse_negated_state("no granules", pos), (True, "granules"))
        self.assertEqual(builder.parse_negated_state("non-contiguous", pos), (True, "contiguous"))
        self.assertEqual(builder.parse_negated_state("non contiguous", pos), (True, "contiguous"))
        # Standalone "no" (as in yes/no) is kept as a positive state rather than stripped
        self.assertEqual(builder.parse_negated_state("no", pos), (False, "no"))
        # Tautology guard detects contradictory leads cleanly
        self.assertTrue(builder.lead_has_negation_tautology("convex or not convex", ["convex", "not convex"]))
        self.assertTrue(builder.lead_has_negation_tautology("convex", ["convex"], ["convex"]))
        self.assertFalse(builder.lead_has_negation_tautology("not convex", ["flat"], ["convex"]))
        self.assertFalse(builder.lead_has_negation_tautology("flat or concave", ["flat", "concave"], ["convex"]))

    def test_convex_not_convex_flat_never_produces_tautology_and_excludes_strictly(self):
        # NEG-1, NEG-2: convex; NEG-3, NEG-4: not convex; NEG-5, NEG-6: flat
        _add_fact("n1", "species:NEG-1", label="convex")
        _add_fact("n2", "species:NEG-2", label="convex")
        _add_fact("n3", "species:NEG-3", label="not convex")
        _add_fact("n4", "species:NEG-4", label="not convex")
        _add_fact("n5", "species:NEG-5", label="flat")
        _add_fact("n6", "species:NEG-6", label="flat")

        matrix = builder.build_scope_matrix(scope="genus:Negativus")
        char_obj = matrix.char_by_id["state:frons|curvature"]
        # Positive states must NOT include "not convex"
        self.assertEqual(set(char_obj.states.keys()), {"convex", "flat"})
        self.assertIn("convex", char_obj.excluded_states)
        self.assertEqual(len(char_obj.excluded_states["convex"]), 2)

        step = builder.evaluate_step(scope="genus:Negativus")
        couplet = step["couplet"]
        self.assertIsNotNone(couplet)
        lead_a = couplet["lead_a"]
        lead_b = couplet["lead_b"]

        # Hard invariant: neither lead may ever combine convex and not convex
        self.assertFalse(builder.lead_has_negation_tautology(lead_a["label"], lead_a["states"], lead_a.get("exclude_states", ())))
        self.assertFalse(builder.lead_has_negation_tautology(lead_b["label"], lead_b["states"], lead_b.get("exclude_states", ())))
        self.assertNotIn("convex or not convex", lead_a["label"].lower())
        self.assertNotIn("convex or not convex", lead_b["label"].lower())

        # Optimal split separates convex (2) vs not convex (4: NEG-3, NEG-4, NEG-5, NEG-6)
        self.assertEqual(lead_a["label"], "convex")
        self.assertEqual(lead_a["count"], 2)
        self.assertEqual(lead_b["label"], "not convex")
        self.assertEqual(lead_b["count"], 4)
        self.assertEqual(lead_b["exclude_states"], ["convex"])

        # Choosing Lead A ("convex") matches ONLY NEG-1 & NEG-2; NEG-3/4 ("not convex") are strictly excluded
        after_a = builder.evaluate_step(
            scope="genus:Negativus",
            observations=[
                {
                    "char_id": "state:frons|curvature",
                    "kind": "categorical",
                    "states": lead_a["states"],
                    "exclude_states": lead_a["exclude_states"],
                    "label": lead_a["label"],
                    "source": "guided",
                }
            ],
        )
        self.assertEqual({c["species_id"] for c in after_a["candidates"]}, {"NEG-1", "NEG-2"})

        # Choosing Lead B ("not convex") includes NEG-3, NEG-4, NEG-5, NEG-6 and strictly excludes NEG-1 & NEG-2
        after_b = builder.evaluate_step(
            scope="genus:Negativus",
            observations=[
                {
                    "char_id": "state:frons|curvature",
                    "kind": "categorical",
                    "states": lead_b["states"],
                    "exclude_states": lead_b["exclude_states"],
                    "label": lead_b["label"],
                    "source": "guided",
                }
            ],
        )
        self.assertEqual({c["species_id"] for c in after_b["candidates"]}, {"NEG-3", "NEG-4", "NEG-5", "NEG-6"})

        # Full bracketed tree also never produces tautological leads
        tree = builder.build_tree(scope="genus:Negativus")
        for c in tree["couplets"]:
            self.assertFalse(builder.lead_has_negation_tautology(c["lead_a"]["label"]))
            self.assertFalse(builder.lead_has_negation_tautology(c["lead_b"]["label"]))

    def test_pure_binary_x_vs_not_x_split_works_without_other_positive_states(self):
        _add_fact("pb1", "species:NEG-1", label="impressed", aspect="relief")
        _add_fact("pb2", "species:NEG-2", label="impressed", aspect="relief")
        _add_fact("pb3", "species:NEG-3", label="not impressed", aspect="relief")
        _add_fact("pb4", "species:NEG-4", label="not impressed", aspect="relief")

        step = builder.evaluate_step(scope="genus:Negativus")
        couplet = step["couplet"]
        self.assertIsNotNone(couplet)
        self.assertEqual(couplet["lead_a"]["label"], "impressed")
        self.assertEqual(couplet["lead_a"]["count"], 2)
        self.assertEqual(couplet["lead_b"]["label"], "not impressed")
        self.assertEqual(couplet["lead_b"]["count"], 2)
        self.assertEqual(couplet["lead_b"]["exclude_states"], ["impressed"])
        self.assertEqual(couplet["both_count"], 0)

    def test_unrelated_negation_stays_compatible_with_both_positive_leads_and_polymorphic_not_tautology(self):
        # NEG-1=flat, NEG-2=concave, NEG-3=not convex (compatible with both flat and concave!)
        # NEG-4=convex + not convex (polymorphic!)
        _add_fact("u1", "species:NEG-1", label="flat")
        _add_fact("u2", "species:NEG-2", label="concave")
        _add_fact("u3", "species:NEG-3", label="not convex")
        _add_fact("u4a", "species:NEG-4", label="convex")
        _add_fact("u4b", "species:NEG-4", label="not convex")

        matrix = builder.build_scope_matrix(scope="genus:Negativus")
        char_obj = matrix.char_by_id["state:frons|curvature"]
        # When restricted to {NEG-1, NEG-2, NEG-3} (where active positive states are {flat, concave}):
        # NEG-3 only says "not convex" so it must not contradict either "flat" or "concave"
        sub_idxs = {
            i for i, sp in enumerate(matrix.species)
            if sp.species_id in ("NEG-1", "NEG-2", "NEG-3")
        }
        neg3_idx = next(i for i, sp in enumerate(matrix.species) if sp.species_id == "NEG-3")
        split = builder._categorical_split(char_obj, sub_idxs)
        self.assertIsNotNone(split)
        self.assertIn(neg3_idx, split["both"])
        self.assertFalse(builder.lead_has_negation_tautology(split["lead_a"]["label"], split["lead_a"]["states"], split["lead_a"]["exclude_states"]))
        self.assertFalse(builder.lead_has_negation_tautology(split["lead_b"]["label"], split["lead_b"]["states"], split["lead_b"]["exclude_states"]))

        # Over the full pool including polymorphic NEG-4, no lead label ever creates a tautology
        full_split = builder._categorical_split(char_obj, set(range(matrix.n_species)))
        self.assertIsNotNone(full_split)
        self.assertFalse(builder.lead_has_negation_tautology(full_split["lead_a"]["label"], full_split["lead_a"]["states"], full_split["lead_a"]["exclude_states"]))
        self.assertFalse(builder.lead_has_negation_tautology(full_split["lead_b"]["label"], full_split["lead_b"]["states"], full_split["lead_b"]["exclude_states"]))


class BayesianErrorRecoveryAndNoveltyTests(PageBehaviourCase):
    """Test error-tolerant Bayesian scoring, conflict disambiguation, convergence, and open-set novelty alerts."""

    def setUp(self):
        super().setUp()
        builder.clear_key_cache()
        KnowledgeRelease.objects.create(version="v0.0-synth-bayes")
        self.species_ids = []
        for idx, ep in enumerate(("spinosus", "spiculatus", "parvus", "minutus", "medius"), start=1):
            sp_id = f"BAY-{idx}"
            self.species_ids.append(sp_id)
            make_taxon(
                valid_species_id=sp_id,
                scientific_name=f"Bayesius {ep}",
                genus="Bayesius",
                tribe="Bayesini",
                subfamily="Bayesinae",
            )

        # Group A: spiky & large (3.6-3.8 mm), smooth pronotum; BAY-1 concave frons, BAY-2 convex frons
        # Group B: smooth & very small (1.1-1.3 mm), granulate pronotum; BAY-3 concave frons, BAY-4 convex frons
        # Distractor BAY-5: smooth & large (3.7 mm), reticulate pronotum, flat frons
        traits = [
            ("BAY-1", "spiky", "3.6 mm", "smooth", "concave"),
            ("BAY-2", "spiky", "3.8 mm", "smooth", "convex"),
            ("BAY-3", "smooth", "1.1 mm", "granulate", "concave"),
            ("BAY-4", "smooth", "1.3 mm", "granulate", "convex"),
            ("BAY-5", "smooth", "3.7 mm", "reticulate", "flat"),
        ]
        for idx, (sp_id, arm, size_mm, pron, frons) in enumerate(traits, start=1):
            subj = f"species:{sp_id}"
            _add_fact(f"b-arm-{idx}", subj, label=arm, group="elytral declivity", region="elytra", aspect="armature")
            _add_fact(f"b-len-{idx}", subj, section="size", predicate="has_measurement", label=size_mm, group="", region="", aspect="body length")
            _add_fact(f"b-pro-{idx}", subj, label=pron, group="pronotum", region="thorax", aspect="surface")
            _add_fact(f"b-fro-{idx}", subj, label=frons, group="frons", region="head", aspect="curvature")

    def test_conflicting_traits_do_not_dead_end_flag_suspected_conflicts_and_converge(self):
        # User enters conflicting traits: "spiky" + body length <= 1.5 mm (0 species match both!)
        obs = [
            {
                "char_id": "state:elytral declivity|armature",
                "kind": "categorical",
                "states": ["spiky"],
                "label": "spiky",
                "source": "matrix",
            },
            {
                "char_id": "size:body length",
                "kind": "numeric",
                "op": "le",
                "value": 1.5,
                "label": "<= 1.5 mm",
                "source": "guided",
            },
        ]
        step1 = builder.evaluate_step(scope="genus:Bayesius", observations=obs)

        # Must NOT dead-end at 0 matches!
        self.assertTrue(step1["has_conflicts"])
        self.assertEqual(step1["exact_match_count"], 0)
        self.assertFalse(step1["unusual_combination"])
        self.assertEqual(step1["novelty_alert"], "")
        self.assertGreaterEqual(step1["remaining_count"], 4)

        top4_ids = {c["species_id"] for c in step1["candidates"][:4]}
        self.assertEqual(top4_ids, {"BAY-1", "BAY-2", "BAY-3", "BAY-4"})
        for cand in step1["candidates"][:4]:
            self.assertEqual(cand["mismatch_count"], 1)
            self.assertEqual(cand["matched_count"], 1)
            self.assertEqual(len(cand["conflicts"]), 1)

        # Both conflicting traits are flagged across the competing 1-mismatch hypotheses
        self.assertIn("state:elytral declivity|armature", step1["suspected_conflicts"])
        self.assertIn("size:body length", step1["suspected_conflicts"])

        # Next Guided Question must pick pronotum surface (separates spiky group vs small group cleanly!)
        self.assertIsNotNone(step1["couplet"])
        self.assertEqual(step1["couplet"]["char_id"], "state:pronotum|surface")

        # User answers confirming question: pronotum surface = smooth
        obs.append(
            {
                "char_id": "state:pronotum|surface",
                "kind": "categorical",
                "states": ["smooth"],
                "label": "smooth",
                "source": "guided",
            }
        )
        step2 = builder.evaluate_step(scope="genus:Bayesius", observations=obs)
        # Group A (BAY-1, BAY-2) jumps decisively to the top with only 1 conflict (body length)
        self.assertEqual({c["species_id"] for c in step2["candidates"][:2]}, {"BAY-1", "BAY-2"})
        self.assertEqual(step2["suspected_conflicts"], ["size:body length"])
        self.assertFalse(step2["unusual_combination"])
        # Next Guided Question separates BAY-1 vs BAY-2 via frons curvature
        self.assertIsNotNone(step2["couplet"])
        self.assertEqual(step2["couplet"]["char_id"], "state:frons|curvature")

        # User answers frons = concave -> BAY-1 converges cleanly to Rank #1!
        obs.append(
            {
                "char_id": "state:frons|curvature",
                "kind": "categorical",
                "states": ["concave"],
                "label": "concave",
                "source": "guided",
            }
        )
        step3 = builder.evaluate_step(scope="genus:Bayesius", observations=obs)
        winner = step3["candidates"][0]
        self.assertEqual(winner["species_id"], "BAY-1")
        self.assertEqual(winner["matched_count"], 3)
        self.assertEqual(winner["mismatch_count"], 1)
        self.assertEqual(winner["conflicts"][0]["char_id"], "size:body length")
        self.assertGreater(winner["score_pct"], 70.0)
        self.assertEqual(step3["suspected_conflicts"], ["size:body length"])

    def test_open_set_novelty_alert_triggers_only_when_all_known_species_have_2_plus_contradictions(self):
        # Clean 3/3 match -> novelty_alert MUST stay off
        clean_obs = [
            {"char_id": "state:elytral declivity|armature", "kind": "categorical", "states": ["spiky"], "source": "matrix"},
            {"char_id": "size:body length", "kind": "numeric", "op": "eq", "value": 3.6, "source": "matrix"},
            {"char_id": "state:pronotum|surface", "kind": "categorical", "states": ["smooth"], "source": "matrix"},
        ]
        res_clean = builder.evaluate_step(scope="genus:Bayesius", observations=clean_obs)
        self.assertFalse(res_clean["unusual_combination"])
        self.assertEqual(res_clean["novelty_alert"], "")

        # Novel combination not present in any known species:
        # spiky + 1.2 mm + reticulate + flat -> every known species has >= 2 contradictions!
        # Wait: check BAY-1/2 (mismatch size, pronotum, frons = 3), BAY-3/4 (mismatch spiky, pronotum, frons = 3),
        # BAY-5 (mismatch spiky, size = 2). Every species has >= 2 contradictions!
        novel_obs = [
            {"char_id": "state:elytral declivity|armature", "kind": "categorical", "states": ["spiky"], "source": "matrix"},
            {"char_id": "size:body length", "kind": "numeric", "op": "eq", "value": 1.2, "source": "matrix"},
            {"char_id": "state:pronotum|surface", "kind": "categorical", "states": ["reticulate"], "source": "matrix"},
        ]
        res_novel = builder.evaluate_step(scope="genus:Bayesius", observations=novel_obs)
        self.assertTrue(res_novel["unusual_combination"])
        self.assertEqual(res_novel["novelty_alert"], builder.NOVELTY_ALERT_MESSAGE)
        self.assertGreater(len(res_novel["candidates"]), 0)

    def test_numeric_near_miss_tolerance_and_missing_data_preservation(self):
        # Add BAY-6 with ONLY pronotum surface recorded (unrecorded on body length and armature)
        make_taxon(
            valid_species_id="BAY-6",
            scientific_name="Bayesius incognitus",
            genus="Bayesius",
            tribe="Bayesini",
            subfamily="Bayesinae",
        )
        _add_fact("b-pro-6", "species:BAY-6", label="smooth", group="pronotum", region="thorax", aspect="surface")
        builder.clear_key_cache()

        # Enter 3.4 mm: within 15% of BAY-1 (3.6 mm -> tol=0.51 mm) -> soft near-miss, 0 conflicts!
        # Far outside BAY-3 (1.1 mm) -> clear mismatch!
        res = builder.evaluate_step(
            scope="genus:Bayesius",
            observations=[{"char_id": "size:body length", "kind": "numeric", "op": "eq", "value": 3.4, "source": "matrix"}],
        )
        by_id = {c["species_id"]: c for c in res["candidates"]}
        self.assertIn("BAY-1", by_id)
        self.assertEqual(by_id["BAY-1"]["mismatch_count"], 0)
        self.assertEqual(by_id["BAY-1"]["near_count"], 1)
        # Unrecorded BAY-6 is NEVER eliminated in default Bayesian mode
        self.assertIn("BAY-6", by_id)
        self.assertEqual(by_id["BAY-6"]["evaluated_count"], 0)
        self.assertEqual(by_id["BAY-6"]["mismatch_count"], 0)

    def test_hybrid_matrix_and_guided_observations_work_together_via_http(self):
        self.client.force_login(self.superuser)
        step_url = reverse("ai_key_step")

        # Initial root payload includes cached matrix_characters grouped by body region
        r0 = self.client.post(step_url, data=json.dumps({"scope": "genus:Bayesius"}), content_type="application/json")
        self.assertEqual(r0.status_code, 200)
        d0 = r0.json()
        self.assertIn("matrix_characters", d0)
        matrix_by_id = {m["char_id"]: m for m in d0["matrix_characters"]}
        self.assertIn("size:body length", matrix_by_id)
        self.assertEqual(matrix_by_id["size:body length"]["region_key"], "size")
        self.assertEqual(matrix_by_id["size:body length"]["min_value"], 1.1)
        self.assertEqual(matrix_by_id["size:body length"]["max_value"], 3.8)
        self.assertEqual(matrix_by_id["state:elytral declivity|armature"]["region_key"], "declivity")
        self.assertEqual(matrix_by_id["state:pronotum|surface"]["region_key"], "thorax")
        self.assertEqual(matrix_by_id["state:frons|curvature"]["region_key"], "head")

        # Enter body length 3.6 mm in Matrix + frons=concave in Guided -> converges cleanly on BAY-1!
        r1 = self.client.post(
            step_url,
            data=json.dumps(
                {
                    "scope": "genus:Bayesius",
                    "observations": [
                        {"char_id": "size:body length", "kind": "numeric", "op": "eq", "value": 3.6, "source": "matrix"},
                        {"char_id": "state:frons|curvature", "kind": "categorical", "states": ["concave"], "source": "guided"},
                    ],
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(r1.status_code, 200)
        d1 = r1.json()
        self.assertEqual(d1["exact_match_count"], 1)
        self.assertIsNotNone(d1["top_match"])
        self.assertEqual(d1["top_match"]["species_id"], "BAY-1")
        self.assertEqual(d1["candidates"][0]["species_id"], "BAY-1")


class MinimalistKeyUiTests(PageBehaviourCase):
    """Verify minimalist UI redesign, clutter removal, and zero forbidden dashes."""

    def test_rendered_key_page_has_minimalist_hybrid_controls_and_zero_removed_clutter(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(reverse("ai_key"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")

        # Required minimalist hybrid elements
        self.assertIn('data-testid="tk-preview-badge">In development</span>', html)
        self.assertIn('data-testid="tk-scope-picker"', html)
        self.assertIn('data-testid="tk-options"', html)
        self.assertIn('data-testid="tk-step-view"', html)
        self.assertIn('data-testid="tk-matrix-panel"', html)
        self.assertIn("Filter by description", html)
        self.assertIn("Likely species", html)

        # Filter by description starts collapsed by default (no open attribute on <details>)
        matrix_start = html.index('id="tk-matrix-details"')
        matrix_tag = html[html.rfind("<details", 0, matrix_start) : html.index(">", matrix_start) + 1]
        self.assertNotIn(" open", matrix_tag)

        # Full tree UI and clutter elements intentionally removed
        for removed in (
            "tk-view-switch",
            "tk-mode-step",
            "tk-mode-tree",
            "tk-tree-view",
            "tk-copy-tree-btn",
            "Full tree",
            "Full bracketed key",
            "data-tree-url",
            "data-initial-view",
            "Published key",
            "tk-source-mode",
            "tk-include-unrecorded",
            "Keep unrecorded",
            "Scope diagnostics",
            "Contributing published keys",
            "tk-diagnostics-card",
            "exclusive species",
        ):
            self.assertNotIn(removed, html)

        # Zero forbidden dashes in the rendered key workspace section and template source
        section_match = re.search(
            r'<section id="taxonomy-key-page".*?</section>',
            html,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(section_match)
        section_html = section_match.group(0)
        tpl = (ROOT / "templates" / "beetles" / "taxonomy_key.html").read_text(encoding="utf-8")
        for forbidden in ("\u2014", "&mdash;", "\u2013", "&ndash;", " - "):
            self.assertNotIn(forbidden, section_html)
            self.assertNotIn(forbidden, tpl)

    def test_js_and_python_files_contain_no_removed_clutter_or_forbidden_dashes(self):
        js = (ROOT / "static" / "js" / "taxonomy_key.js").read_text(encoding="utf-8")
        for removed_js in (
            "Published key",
            "exclusive species",
            "in both leads",
            "Choose another character",
            "Keep unrecorded",
            "Scope diagnostics",
            "matrixDetails.open = true",
            "matrixTouched",
            "tk-mode-tree",
            "tk-tree-view",
            "Full bracketed key",
            "Copy key as text",
        ):
            self.assertNotIn(removed_js, js)
        key_css = (ROOT / "static" / "css" / "taxonomy_key.css").read_text(encoding="utf-8")
        self.assertNotIn(".tk-view-switch", key_css)
        self.assertNotIn(".tk-tree-panel", key_css)
        for forbidden in ("\u2014", "&mdash;", "\u2013", "&ndash;"):
            self.assertNotIn(forbidden, js)
        for match in re.finditer(r'"([^"]*)"|\'([^\']*)\'', js):
            literal = match.group(1) if match.group(1) is not None else match.group(2)
            self.assertNotIn(" - ", literal, f"Spaced hyphen in JS string: {literal!r}")

        for rel in (
            Path("beetles_app") / "knowledge_key_builder.py",
            Path("beetles_app") / "knowledge_key_views.py",
        ):
            src = (ROOT / rel).read_text(encoding="utf-8")
            for forbidden in ("\u2014", "&mdash;", "\u2013", "&ndash;"):
                self.assertNotIn(forbidden, src, f"Forbidden dash {forbidden!r} in {rel}")
            for node in ast.walk(ast.parse(src)):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    self.assertNotIn(" - ", node.value, f"Spaced hyphen in {rel}: {node.value!r}")
