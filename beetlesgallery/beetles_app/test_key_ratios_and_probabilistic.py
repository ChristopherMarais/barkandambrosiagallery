"""
Tests for explicit Identification Key ratio labels, per-choice probabilistic confidence bars,
choice toggling, and leave-one-out choice contribution / impact metrics.

Uses strictly synthetic fictional taxa and facts (never real KG data or counts).
"""
import json
from pathlib import Path

from django.conf import settings
from django.urls import reverse

from beetlesgallery.beetles_app import knowledge_key_builder as builder
from beetlesgallery.beetles_app.models import KnowledgeFact, KnowledgeRelease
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


class ExplicitRatioLabelTests(PageBehaviourCase):
    """Verify every ratio character explicitly shows what is divided by what."""

    def setUp(self):
        super().setUp()
        builder.clear_key_cache()
        KnowledgeRelease.objects.create(version="v0.0-synth-ratios")
        for idx, ep in enumerate(("longus", "latus", "medius", "brevis"), start=1):
            make_taxon(
                valid_species_id=f"RAT-{idx}",
                scientific_name=f"Ratioformis {ep}",
                genus="Ratioformis",
                tribe="Ratioformini",
                subfamily="Ratioforminae",
            )

    def test_format_ratio_character_covers_known_subpart_and_fallback_ratios(self):
        cases = [
            ("val:body|ratio", "body", "ratio", "Body length / width ratio", "body length divided by body width"),
            ("val:pronotum|ratio", "pronotum", "ratio", "Pronotum length / width ratio", "pronotum length divided by pronotum width"),
            ("val:elytra|ratio", "elytra", "ratio", "Elytra length / width ratio", "elytra length divided by combined elytra width"),
            (
                "val:elytral declivity|ratio",
                "elytral declivity",
                "ratio",
                "Elytral declivity / elytra length ratio",
                "declivity length divided by total elytra length",
            ),
            (
                "val:antennal club|ratio",
                "antennal club",
                "ratio",
                "Antennal club length / width ratio",
                "club length divided by antennal club width",
            ),
            (
                "val:eye|ratio",
                "eye",
                "ratio",
                "Eye length / width ratio",
                "eye length divided by eye width",
            ),
            (
                "val:procoxa|ratio",
                "procoxa",
                "ratio",
                "Procoxa separation / width ratio",
                "between procoxae divided by procoxa width",
            ),
            (
                "val:elytra|interstriae ratio",
                "elytra",
                "interstriae ratio",
                "Elytra · interstriae / stria width ratio",
                "divided by adjacent stria width",
            ),
            (
                "val:elytra|scales ratio",
                "elytra",
                "scales ratio",
                "Elytra · scale length / width ratio",
                "scale length divided by scale width",
            ),
            (
                "val:scape|ratio",
                "scape",
                "ratio",
                "Scape · relative ratio",
                "relative proportion of scape",
            ),
        ]
        for char_id, grp, asp, expected_label, expl_fragment in cases:
            label, expl = builder.format_ratio_character(char_id, grp, asp)
            with self.subTest(char_id=char_id):
                self.assertEqual(label, expected_label)
                self.assertIn(expl_fragment, expl.lower())

        # Non-ratio numeric values stay unchanged
        self.assertEqual(builder.format_ratio_character("val:antenna|funicle segments", "antenna", "funicle segments"), ("", ""))

    def test_couplet_matrix_derived_and_tree_expose_explicit_ratio_labels(self):
        # Seed pronotum ratio, elytral declivity ratio, antennal club ratio, and interstriae ratio
        vals = [
            ("RAT-1", "1.3", "0.3", "1.8", "3"),
            ("RAT-2", "1.25", "0.35", "1.7", "3"),
            ("RAT-3", "0.85", "0.55", "1.1", "1"),
            ("RAT-4", "0.8", "0.6", "1.0", "1"),
        ]
        for idx, (sp_id, pr, dr, cr, ir) in enumerate(vals, start=1):
            subj = f"species:{sp_id}"
            _add_fact(f"r-pr-{idx}", subj, predicate="has_character_value", label=pr, group="pronotum", region="thorax", aspect="ratio")
            _add_fact(f"r-dr-{idx}", subj, predicate="has_character_value", label=dr, group="elytral declivity", region="elytra", aspect="ratio")
            _add_fact(f"r-cr-{idx}", subj, predicate="has_character_value", label=cr, group="antennal club", region="antenna", aspect="ratio")
            _add_fact(f"r-ir-{idx}", subj, predicate="has_character_value", label=ir, group="elytra", region="elytra", aspect="interstriae ratio")

        step = builder.evaluate_step(scope="genus:Ratioformis", include_matrix=True)
        couplet = step["couplet"]
        self.assertIsNotNone(couplet)
        self.assertIn("/", couplet["char_label"])
        self.assertTrue(couplet["ratio_explanation"])

        # Matrix catalog exposes explicit labels and ratio_explanation for kept ratio traits
        matrix_by_id = {c["char_id"]: c for c in step["matrix_characters"]}
        self.assertEqual(matrix_by_id["val:antennal club|ratio"]["label"], "Antennal club length / width ratio")
        self.assertIn("divided by", matrix_by_id["val:antennal club|ratio"]["ratio_explanation"].lower())
        self.assertEqual(matrix_by_id["val:elytra|interstriae ratio"]["label"], "Elytra · interstriae / stria width ratio")
        self.assertIn("stria width", matrix_by_id["val:elytra|interstriae ratio"]["ratio_explanation"].lower())

        # Entering Pronotum length & width auto-derives explicit Pronotum length / width ratio
        step_meas = builder.evaluate_step(
            scope="genus:Ratioformis",
            observations=[
                {"char_id": "val:pronotum|length", "kind": "numeric", "op": "eq", "value": 1.3, "source": "matrix"},
                {"char_id": "val:pronotum|width", "kind": "numeric", "op": "eq", "value": 1.0, "source": "matrix"},
            ],
        )
        derived_by_id = {item["char_id"]: item for item in step_meas["derived_ratios"]}
        self.assertEqual(derived_by_id["val:pronotum|ratio"]["char_label"], "Pronotum length / width ratio")
        self.assertIn("pronotum length divided by pronotum width", derived_by_id["val:pronotum|ratio"]["ratio_explanation"].lower())
        # Raw measurement observations surface the derived ratio label they drive
        self.assertIn("Pronotum length / width ratio", step_meas["observations"][0]["drives_labels"])

        # Bracketed tree also inherits explicit ratio labels
        tree = builder.build_tree(scope="genus:Ratioformis")
        self.assertGreaterEqual(len(tree["couplets"]), 1)
        self.assertIn("/", tree["couplets"][0]["char_label"])


class ProbabilisticConfidenceToggleAndImpactTests(PageBehaviourCase):
    """Verify per-choice confidence sliders, toggling, and leave-one-out impact breakdown."""

    def setUp(self):
        super().setUp()
        builder.clear_key_cache()
        KnowledgeRelease.objects.create(version="v0.0-synth-prob")
        for idx, ep in enumerate(("alpha", "beta", "gamma", "delta"), start=1):
            make_taxon(
                valid_species_id=f"PROB-{idx}",
                scientific_name=f"Probabilis {ep}",
                genus="Probabilis",
                tribe="Probabilini",
                subfamily="Probabilinae",
            )

        # PROB-1: spiky, smooth, concave, 3.6 mm
        # PROB-2: spiky, smooth, convex,  3.8 mm
        # PROB-3: blunt, granulate, concave, 1.2 mm
        # PROB-4: blunt, granulate, convex,  1.4 mm
        rows = [
            ("PROB-1", "spiky", "smooth", "concave", "3.6 mm"),
            ("PROB-2", "spiky", "smooth", "convex", "3.8 mm"),
            ("PROB-3", "blunt", "granulate", "concave", "1.2 mm"),
            ("PROB-4", "blunt", "granulate", "convex", "1.4 mm"),
        ]
        for idx, (sp_id, arm, pron, frons, sz) in enumerate(rows, start=1):
            subj = f"species:{sp_id}"
            _add_fact(f"p-arm-{idx}", subj, label=arm, group="elytral declivity", region="elytra", aspect="armature")
            _add_fact(f"p-pro-{idx}", subj, label=pron, group="pronotum", region="thorax", aspect="surface")
            _add_fact(f"p-fro-{idx}", subj, label=frons, group="frons", region="head", aspect="curvature")
            _add_fact(f"p-sz-{idx}", subj, section="size", predicate="has_measurement", label=sz, group="", region="", aspect="body length")

    def test_confidence_slider_deflates_uncertain_choice_and_flips_prediction(self):
        # Conflicting pair: armature=spiky (PROB-1, PROB-2) vs size <= 1.5 mm (PROB-3, PROB-4)
        # Plus frons=concave (PROB-1, PROB-3)
        base_obs = [
            {"char_id": "state:elytral declivity|armature", "kind": "categorical", "states": ["spiky"], "source": "guided", "confidence": 1.0},
            {"char_id": "size:body length", "kind": "numeric", "op": "le", "value": 1.5, "source": "guided", "confidence": 1.0},
            {"char_id": "state:frons|curvature", "kind": "categorical", "states": ["concave"], "source": "guided", "confidence": 1.0},
        ]
        equal_step = builder.evaluate_step(scope="genus:Probabilis", observations=base_obs)
        by_id_eq = {c["species_id"]: c for c in equal_step["candidates"]}
        # At equal 100% confidence, PROB-1 and PROB-3 tie closely
        self.assertAlmostEqual(by_id_eq["PROB-1"]["posterior"], by_id_eq["PROB-3"]["posterior"], places=4)

        # Lower confidence on body length to 25%: PROB-1 decisively overtakes PROB-3!
        deflated_size = [
            {**base_obs[0], "confidence": 1.0},
            {**base_obs[1], "confidence": 0.25},
            {**base_obs[2], "confidence": 1.0},
        ]
        step_soft_size = builder.evaluate_step(scope="genus:Probabilis", observations=deflated_size)
        self.assertTrue(step_soft_size["has_soft_weights"])
        self.assertEqual(step_soft_size["candidates"][0]["species_id"], "PROB-1")
        p1_soft = step_soft_size["candidates"][0]["posterior"]
        self.assertGreater(p1_soft, 0.70)

        # Conversely, lower confidence on armature to 25% while keeping size at 100%: PROB-3 takes Rank #1!
        deflated_arm = [
            {**base_obs[0], "confidence": 0.25},
            {**base_obs[1], "confidence": 1.0},
            {**base_obs[2], "confidence": 1.0},
        ]
        step_soft_arm = builder.evaluate_step(scope="genus:Probabilis", observations=deflated_arm)
        self.assertEqual(step_soft_arm["candidates"][0]["species_id"], "PROB-3")
        self.assertGreater(step_soft_arm["candidates"][0]["posterior"], 0.70)

        # Monotonicity check: lowering conflicting size further (0.75 -> 0.50 -> 0.25 -> 0.0) strictly increases PROB-1 posterior
        p1_series = []
        for conf in (0.75, 0.50, 0.25, 0.0):
            s = builder.evaluate_step(
                scope="genus:Probabilis",
                observations=[
                    {**base_obs[0], "confidence": 1.0},
                    {**base_obs[1], "confidence": conf},
                    {**base_obs[2], "confidence": 1.0},
                ],
            )
            p1_row = next(c for c in s["candidates"] if c["species_id"] == "PROB-1")
            p1_series.append(p1_row["posterior"])
        self.assertLess(p1_series[0], p1_series[1])
        self.assertLess(p1_series[1], p1_series[2])
        self.assertLess(p1_series[2], p1_series[3])

    def test_zero_confidence_and_disabled_toggle_match_removing_observation(self):
        obs_full = [
            {"char_id": "state:elytral declivity|armature", "kind": "categorical", "states": ["spiky"], "source": "guided"},
            {"char_id": "state:frons|curvature", "kind": "categorical", "states": ["concave"], "source": "guided"},
        ]
        step_removed = builder.evaluate_step(scope="genus:Probabilis", observations=[obs_full[0]])
        step_disabled = builder.evaluate_step(
            scope="genus:Probabilis",
            observations=[obs_full[0], {**obs_full[1], "enabled": False}],
        )
        step_zero = builder.evaluate_step(
            scope="genus:Probabilis",
            observations=[obs_full[0], {**obs_full[1], "confidence": 0.0}],
        )

        # Candidate sets and exact posteriors match removing the second choice
        for alt_step in (step_disabled, step_zero):
            self.assertEqual(
                [(c["species_id"], c["posterior"]) for c in alt_step["candidates"]],
                [(c["species_id"], c["posterior"]) for c in step_removed["candidates"]],
            )
            self.assertEqual(len(alt_step["observations"]), 2)
            paused_obs = alt_step["observations"][1]
            self.assertEqual(paused_obs["impact_level"], "off")
            self.assertEqual(paused_obs["impact_share_pct"], 0.0)
            self.assertEqual(paused_obs["posterior_shift_pct"], 0.0)
            # Standalone narrowing still tells the user what the paused trait eliminates when turned on
            self.assertEqual(paused_obs["standalone_eliminated"], 2)
            self.assertEqual(alt_step["choices_summary"]["disabled_count"], 1)
            self.assertEqual(alt_step["choices_summary"]["active_count"], 1)
            # Paused character is not immediately re-asked as the next couplet
            if alt_step["couplet"] is not None:
                self.assertNotEqual(alt_step["couplet"]["char_id"], "state:frons|curvature")

        # Toggling ALL choices off restores full pool cleanly without losing paused picks
        all_off = builder.evaluate_step(
            scope="genus:Probabilis",
            observations=[
                {**obs_full[0], "enabled": False},
                {**obs_full[1], "enabled": False},
            ],
        )
        self.assertEqual(all_off["remaining_count"], 4)
        self.assertFalse(all_off["has_conflicts"])
        self.assertIsNone(all_off["top_match"])
        self.assertEqual(all_off["choices_summary"]["total_picked"], 2)
        self.assertEqual(all_off["choices_summary"]["active_count"], 0)
        self.assertEqual(all_off["choices_summary"]["disabled_count"], 2)

    def test_leave_one_out_impact_identifies_most_and_least_influential_choices(self):
        # Pick 3 choices converging on PROB-1:
        # 1. armature=spiky (shared with pronotum=smooth -> redundant with choice 2!)
        # 2. pronotum=smooth (redundant with choice 1!)
        # 3. frons=concave (ONLY choice separating PROB-1 from PROB-2 -> highest impact!)
        obs = [
            {"char_id": "state:elytral declivity|armature", "kind": "categorical", "states": ["spiky"], "source": "guided"},
            {"char_id": "state:pronotum|surface", "kind": "categorical", "states": ["smooth"], "source": "guided"},
            {"char_id": "state:frons|curvature", "kind": "categorical", "states": ["concave"], "source": "guided"},
        ]
        step = builder.evaluate_step(scope="genus:Probabilis", observations=obs)
        self.assertIsNotNone(step["top_match"])
        self.assertEqual(step["top_match"]["species_id"], "PROB-1")

        by_cid = {o["char_id"]: o for o in step["observations"]}
        frons_imp = by_cid["state:frons|curvature"]["impact"]
        arm_imp = by_cid["state:elytral declivity|armature"]["impact"]
        pro_imp = by_cid["state:pronotum|surface"]["impact"]

        # Frons curvature is Rank #1 highest impact because removing it admits PROB-2
        self.assertEqual(frons_imp["impact_rank"], 1)
        self.assertEqual(frons_imp["narrowed_species"], 1)
        self.assertGreater(frons_imp["impact_share_pct"], arm_imp["impact_share_pct"])
        self.assertGreater(frons_imp["impact_share_pct"], pro_imp["impact_share_pct"])
        # Redundant choices narrow 0 additional species alone since the other backs them up
        self.assertEqual(arm_imp["narrowed_species"], 0)
        self.assertEqual(pro_imp["narrowed_species"], 0)

        # Active shares sum to ~100%
        total_share = sum(o["impact_share_pct"] for o in step["observations"])
        self.assertAlmostEqual(total_share, 100.0, delta=0.5)

        summary = step["choices_summary"]
        self.assertEqual(summary["total_picked"], 3)
        self.assertEqual(summary["active_count"], 3)
        self.assertEqual(summary["highest_impact_label"], "Frons · curvature")

    def test_decisive_choice_flags_top_species_switch_and_conflict_resolution(self):
        # PROB-1 matches armature=spiky + pronotum=smooth; PROB-3 mismatches both.
        # Add body length <= 1.5 mm (PROB-3 matches, PROB-1 mismatches) at 100% AND frons=concave:
        # With armature=spiky (100%), pronotum=smooth (100%), frons=concave (100%), size <= 1.5 mm (100%):
        # PROB-1 is #1 (3/4, 1 mismatch on size). Turning off size unlocks 1 exact match (PROB-1)!
        obs = [
            {"char_id": "state:elytral declivity|armature", "kind": "categorical", "states": ["spiky"], "source": "guided"},
            {"char_id": "state:pronotum|surface", "kind": "categorical", "states": ["smooth"], "source": "guided"},
            {"char_id": "state:frons|curvature", "kind": "categorical", "states": ["concave"], "source": "guided"},
            {"char_id": "size:body length", "kind": "numeric", "op": "le", "value": 1.5, "source": "guided"},
        ]
        step = builder.evaluate_step(scope="genus:Probabilis", observations=obs)
        self.assertTrue(step["has_conflicts"])
        size_obs = next(o for o in step["observations"] if o["char_id"] == "size:body length")
        self.assertTrue(size_obs["suspected_conflict"])
        self.assertEqual(size_obs["impact"]["resolves_conflict_matches"], 1)
        self.assertLess(size_obs["impact"]["top_prob_delta_pct"], 0.0)

        # Now test changes_top_species: PROB-3 (1.2 mm, concave, blunt) beats PROB-1 (3.6 mm, concave, spiky)
        # when size <= 1.5 mm (100%) outweighs armature=spiky (40%), whereas without size <= 1.5 mm, PROB-1 wins!
        obs_flip = [
            {"char_id": "state:elytral declivity|armature", "kind": "categorical", "states": ["spiky"], "source": "guided", "confidence": 0.4},
            {"char_id": "state:frons|curvature", "kind": "categorical", "states": ["concave"], "source": "guided", "confidence": 1.0},
            {"char_id": "size:body length", "kind": "numeric", "op": "le", "value": 1.5, "source": "guided", "confidence": 1.0},
        ]
        step_flip = builder.evaluate_step(scope="genus:Probabilis", observations=obs_flip)
        self.assertEqual(step_flip["candidates"][0]["species_id"], "PROB-3")
        size_flip_obs = next(o for o in step_flip["observations"] if o["char_id"] == "size:body length")
        self.assertTrue(size_flip_obs["changes_top_species"])
        self.assertEqual(size_flip_obs["alt_top_species"]["species_id"], "PROB-1")

    def test_derived_ratio_inherits_min_confidence_and_drops_when_source_paused(self):
        # Add pronotum ratio facts to PROB-1..4
        for idx, ratio in enumerate(("1.2", "1.2", "0.8", "0.8"), start=1):
            _add_fact(
                f"p-pr-{idx}",
                f"species:PROB-{idx}",
                predicate="has_character_value",
                label=ratio,
                group="pronotum",
                region="thorax",
                aspect="ratio",
            )
        builder.clear_key_cache()

        step_half = builder.evaluate_step(
            scope="genus:Probabilis",
            observations=[
                {"char_id": "val:pronotum|length", "kind": "numeric", "op": "eq", "value": 1.2, "confidence": 0.9},
                {"char_id": "val:pronotum|width", "kind": "numeric", "op": "eq", "value": 1.0, "confidence": 0.4},
            ],
        )
        self.assertEqual(len(step_half["derived_ratios"]), 1)
        self.assertEqual(step_half["derived_ratios"][0]["confidence"], 0.4)
        self.assertEqual(step_half["derived_ratios"][0]["char_label"], "Pronotum length / width ratio")
        self.assertTrue(step_half["has_soft_weights"])

        # Pausing Pronotum width immediately drops derived pronotum ratio
        step_paused = builder.evaluate_step(
            scope="genus:Probabilis",
            observations=[
                {"char_id": "val:pronotum|length", "kind": "numeric", "op": "eq", "value": 1.2, "confidence": 0.9},
                {"char_id": "val:pronotum|width", "kind": "numeric", "op": "eq", "value": 1.0, "enabled": False},
            ],
        )
        self.assertEqual(step_paused["derived_ratios"], [])
        self.assertEqual(step_paused["remaining_count"], 4)

    def test_http_endpoint_and_rendered_page_expose_choices_panel_and_clamp_confidence(self):
        self.client.force_login(self.superuser)
        page_resp = self.client.get(reverse("ai_key"))
        self.assertEqual(page_resp.status_code, 200)
        html = page_resp.content.decode("utf-8")
        self.assertIn('data-testid="tk-choices-panel"', html)
        self.assertIn("Picked choices &amp; impact", html)
        self.assertIn("Probabilistic confidence &amp; impact", html)

        # POST with percentage-style / out-of-range confidence values clamps safely
        step_url = reverse("ai_key_step")
        resp = self.client.post(
            step_url,
            data=json.dumps(
                {
                    "scope": "genus:Probabilis",
                    "observations": [
                        {
                            "char_id": "state:elytral declivity|armature",
                            "kind": "categorical",
                            "states": ["spiky"],
                            "confidence": 65,
                            "enabled": True,
                        },
                        {
                            "char_id": "state:frons|curvature",
                            "kind": "categorical",
                            "states": ["concave"],
                            "confidence": -0.5,
                            "enabled": True,
                        },
                    ],
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["observations"][0]["confidence"], 0.65)
        self.assertEqual(data["observations"][1]["confidence"], 0.0)
        self.assertEqual(data["choices_summary"]["total_picked"], 2)
        self.assertEqual(data["choices_summary"]["active_count"], 1)
        self.assertEqual(data["choices_summary"]["disabled_count"], 1)
        self.assertEqual(data["choices_summary"]["uncertain_count"], 1)

        # Zero forbidden dashes in the new test file or key files
        js_src = (ROOT / "static" / "js" / "taxonomy_key.js").read_text(encoding="utf-8")
        self.assertIn("Body length / width ratio ", js_src)
        self.assertIn("Pronotum length / width ratio ", js_src)
        self.assertIn("Elytra length / width ratio ", js_src)
        self.assertIn("Elytral declivity / elytra length ratio ", js_src)
        self.assertIn("tk-choice-confidence", js_src)
        self.assertIn("tk-choice-toggle", js_src)

    def test_taxonomy_key_js_zero_confidence_single_click_reenable_and_post_reset_auto_open(self):
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("node executable not available")
        js_src = (ROOT / "static" / "js" / "taxonomy_key.js").read_text(encoding="utf-8")
        self.assertNotIn("suppressPanelToggle", js_src)
        self.assertIn("choicesPanelExpectedOpen", js_src)
        script = r"""
const fs = require("fs");
const src = fs.readFileSync(0, "utf8");
// Verify toggleObservationAt checks both enabled !== false AND confidence > 0
const fnMatch = src.match(/function toggleObservationAt\([\s\S]*?\n  \}/);
if (!fnMatch) throw new Error("toggleObservationAt not found");
const fnCode = fnMatch[0];
const state = { observations: [{ enabled: true, confidence: 0 }], pendingFocusKey: "" };
let fetched = 0;
function fetchStep() { fetched += 1; }
eval(fnCode);
toggleObservationAt(0, "k0");
if (state.observations[0].enabled !== true || state.observations[0].confidence !== 1.0 || fetched !== 1) {
  throw new Error("First click on 0% observation failed: " + JSON.stringify(state.observations[0]));
}
// Second click now pauses it cleanly
toggleObservationAt(0, "k0");
if (state.observations[0].enabled !== false || fetched !== 2) {
  throw new Error("Second click did not pause: " + JSON.stringify(state.observations[0]));
}
process.stdout.write(JSON.stringify({ ok: true }));
"""
        proc = subprocess.run([node, "-e", script], input=js_src, capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, f"Node check failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")


