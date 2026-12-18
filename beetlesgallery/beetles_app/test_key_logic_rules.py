"""
Tests for Identification Key logic rules engine, pre-filled entomological catalog,
superuser-only management UI under AI identification -> Data, live audit endpoint,
and CLI audit command.

Uses strictly synthetic fictional taxa and facts (never real KG data or counts).
"""
import ast
from io import StringIO
import json
from pathlib import Path
import re

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import (
    areas,
    knowledge_key_builder as builder,
    knowledge_key_rules as rules_engine,
    site_sections,
)
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    KeyLogicRule,
    KnowledgeFact,
    KnowledgeRelease,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_taxon

User = get_user_model()
ROOT = Path(settings.BASE_DIR) / "beetlesgallery"


def _add_fact(
    fact_id,
    subject,
    *,
    section="traits",
    predicate="has_character_state",
    label="",
    group="elytra",
    region="elytra",
    aspect="puncture density",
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


class KeyLogicRuleEngineTests(PageBehaviourCase):
    """Verify contradictory, non-contiguous, synonym-splitting, and blocked leads are never emitted."""

    def setUp(self):
        super().setUp()
        cache.clear()
        builder.clear_local_cache()
        builder.register_signals()
        rules_engine.ensure_default_key_rules(restore_inactive=True)
        KnowledgeRelease.objects.create(version="v0.0-synth-rules")

    def _make_species(self, prefix, count, genus="Logicus"):
        ids = []
        for idx in range(1, count + 1):
            sp_id = f"{prefix}-{idx}"
            make_taxon(
                valid_species_id=sp_id,
                scientific_name=f"{genus} synth{idx:02d}",
                genus=genus,
                tribe="Logicini",
                subfamily="Logicinae",
            )
            ids.append(sp_id)
        return ids

    def test_sparse_or_abundant_is_never_emitted_and_contiguous_cut_is_chosen(self):
        # Craft exact distribution where unfiltered entropy prefers {sparse, abundant} vs {moderate}
        sp_ids = self._make_species("DENS", 12, genus="Densicus")
        states = (
            ["sparse"] * 3
            + ["abundant"] * 3
            + ["moderate"] * 4
            + ["dense"] * 2
        )
        for idx, (sp_id, st) in enumerate(zip(sp_ids, states), start=1):
            _add_fact(f"d-{idx}", f"species:{sp_id}", label=st, group="elytra", aspect="puncture density")

        step = builder.evaluate_step(scope="genus:Densicus")
        couplet = step["couplet"]
        self.assertIsNotNone(couplet)
        lead_a = set(couplet["lead_a"]["states"])
        lead_b = set(couplet["lead_b"]["states"])

        # Hard invariant: sparse and abundant can NEVER share a lead
        self.assertFalse({"sparse", "abundant"} <= lead_a)
        self.assertFalse({"sparse", "abundant"} <= lead_b)
        self.assertFalse({"sparse", "dense"} <= lead_a)
        self.assertFalse({"sparse", "dense"} <= lead_b)

        # Must be a clean contiguous cut on the density scale
        valid_cuts = {
            (frozenset({"sparse"}), frozenset({"moderate", "dense", "abundant"})),
            (frozenset({"sparse", "moderate"}), frozenset({"dense", "abundant"})),
        }
        pair = (frozenset(lead_a), frozenset(lead_b))
        rev_pair = (frozenset(lead_b), frozenset(lead_a))
        self.assertTrue(pair in valid_cuts or rev_pair in valid_cuts, f"Unexpected density split: {lead_a} vs {lead_b}")

    def test_comparison_operators_never_pair_lt_and_gt_against_eq(self):
        # 3 species '<', 3 species '>', 6 species '=' -> unfiltered 50/50 split would be {<, >} vs {=}
        sp_ids = self._make_species("CMP", 12, genus="Comparus")
        labels = (
            ["pronotum length < pronotum width"] * 3
            + ["pronotum length > pronotum width"] * 3
            + ["pronotum length = pronotum width"] * 6
        )
        for idx, (sp_id, lbl) in enumerate(zip(sp_ids, labels), start=1):
            _add_fact(
                f"cmp-{idx}",
                f"species:{sp_id}",
                predicate="has_comparison",
                label=lbl,
                group="pronotum",
                region="thorax",
                aspect="comparison",
            )

        step = builder.evaluate_step(scope="genus:Comparus")
        couplet = step["couplet"]
        self.assertIsNotNone(couplet)
        a_set = set(couplet["lead_a"]["states"])
        b_set = set(couplet["lead_b"]["states"])
        lt = "pronotum length < pronotum width"
        eq = "pronotum length = pronotum width"
        gt = "pronotum length > pronotum width"

        self.assertFalse({lt, gt} <= a_set)
        self.assertFalse({lt, gt} <= b_set)
        allowed = {
            (frozenset({lt}), frozenset({eq, gt})),
            (frozenset({lt, eq}), frozenset({gt})),
        }
        self.assertTrue(
            (frozenset(a_set), frozenset(b_set)) in allowed
            or (frozenset(b_set), frozenset(a_set)) in allowed,
            f"Unexpected comparison split: {a_set} vs {b_set}",
        )

    def test_all_core_incompatible_opposite_pairs_are_never_combined_in_one_lead(self):
        pairs = (
            ("concave", "convex", "flat", "curvature"),
            ("small", "large", "moderate", "size"),
            ("shining", "opaque", "satin", "lustre"),
            ("unarmed", "dentate", "crenulate", "armature"),
            ("glabrous", "setose", "pruinose", "vestiture"),
            ("absent", "present", "trace", "development"),
            ("acute", "obtuse", "subquadrate", "apex"),
            ("broad", "narrow", "moderate", "width"),
            ("impressed", "elevated", "flat", "relief"),
        )
        for idx, (left, right, middle, aspect) in enumerate(pairs, start=1):
            genus = f"Oppgenus{idx}"
            # 2 left, 2 right, 4 middle -> naive balanced split would pair {left, right} vs {middle}
            sp_ids = self._make_species(f"OPP{idx}", 8, genus=genus)
            vals = [left, left, right, right, middle, middle, middle, middle]
            for s_idx, (sp_id, val) in enumerate(zip(sp_ids, vals), start=1):
                _add_fact(f"opp-{idx}-{s_idx}", f"species:{sp_id}", label=val, group="pronotum", aspect=aspect)

            with self.subTest(pair=(left, right), aspect=aspect):
                step = builder.evaluate_step(scope=f"genus:{genus}")
                couplet = step["couplet"]
                self.assertIsNotNone(couplet)
                a_set = set(couplet["lead_a"]["states"])
                b_set = set(couplet["lead_b"]["states"])
                self.assertFalse({left, right} <= a_set, f"{left} + {right} illegally paired in Lead A")
                self.assertFalse({left, right} <= b_set, f"{left} + {right} illegally paired in Lead B")

    def test_synonym_pairs_are_never_split_across_opposite_leads(self):
        syn_cases = (
            ("rows", "seriate", "confused", "arrangement"),
            ("raised", "elevated", "impressed", "relief"),
            ("dull", "opaque", "shining", "lustre"),
        )
        for idx, (syn_a, syn_b, contrast, aspect) in enumerate(syn_cases, start=1):
            genus = f"Syngenus{idx}"
            # Case A: ONLY synonyms exist -> must NOT emit any split at all!
            sp_only = self._make_species(f"SYNONLY{idx}", 4, genus=f"{genus}Only")
            for s_idx, (sp_id, val) in enumerate(zip(sp_only, [syn_a, syn_a, syn_b, syn_b]), start=1):
                _add_fact(f"so-{idx}-{s_idx}", f"species:{sp_id}", label=val, group="elytra", aspect=aspect)
            with self.subTest(only_synonyms=(syn_a, syn_b)):
                res_only = builder.evaluate_step(scope=f"genus:{genus}Only")
                self.assertIsNone(res_only["couplet"])

            # Case B: Synonyms + contrasting state -> synonyms stay together on one side!
            sp_all = self._make_species(f"SYNALL{idx}", 6, genus=genus)
            for s_idx, (sp_id, val) in enumerate(
                zip(sp_all, [syn_a, syn_a, syn_b, syn_b, contrast, contrast]),
                start=1,
            ):
                _add_fact(f"sa-{idx}-{s_idx}", f"species:{sp_id}", label=val, group="elytra", aspect=aspect)
            with self.subTest(with_contrast=(syn_a, syn_b, contrast)):
                res_all = builder.evaluate_step(scope=f"genus:{genus}")
                couplet = res_all["couplet"]
                self.assertIsNotNone(couplet)
                a_set = set(couplet["lead_a"]["states"])
                b_set = set(couplet["lead_b"]["states"])
                self.assertFalse(syn_a in a_set and syn_b in b_set)
                self.assertFalse(syn_b in a_set and syn_a in b_set)

    def test_blocked_states_and_blocked_characters_are_excluded_from_splits_and_matrix(self):
        sp_ids = self._make_species("BLK", 6, genus="Blockus")
        for idx, (sp_id, st) in enumerate(
            zip(sp_ids, ["variable", "intermediate", "other", "smooth", "granulate", "granulate"]),
            start=1,
        ):
            _add_fact(f"blk-{idx}", f"species:{sp_id}", label=st, group="pronotum", aspect="surface")

        step = builder.evaluate_step(scope="genus:Blockus", include_matrix=True)
        couplet = step["couplet"]
        self.assertIsNotNone(couplet)
        all_lead_states = set(couplet["lead_a"]["states"]) | set(couplet["lead_b"]["states"])
        self.assertEqual(all_lead_states, {"smooth", "granulate"})
        for blocked in ("variable", "intermediate", "other"):
            self.assertNotIn(blocked, all_lead_states)

        matrix_entry = next(
            c for c in step["matrix_characters"] if c["char_id"] == "state:pronotum|surface"
        )
        matrix_state_vals = {s["value"] for s in matrix_entry["states"]}
        self.assertEqual(matrix_state_vals, {"smooth", "granulate"})

        # Block the entire character via a custom BLOCKED_TERM rule with empty terms
        KeyLogicRule.objects.create(
            rule_type=KeyLogicRule.RuleType.BLOCKED_TERM,
            title="Block pronotum surface",
            character_pattern="state:pronotum|surface",
            terms=[],
            active=True,
        )
        after_block = builder.evaluate_step(scope="genus:Blockus", include_matrix=True)
        self.assertIsNone(after_block["couplet"])
        self.assertEqual(after_block["matrix_characters"], [])

    def test_eight_state_ordinal_character_finds_clean_contiguous_split(self):
        # 8 distinct relief states (> 6 triggers ordinal cuts + cluster-aware greedy branch)
        states_8 = [
            "excavated",
            "sulcate",
            "impressed",
            "depressed",
            "flat",
            "low",
            "raised",
            "elevated",
        ]
        sp_ids = self._make_species("ORD8", 16, genus="Ordinus")
        for idx, sp_id in enumerate(sp_ids):
            st = states_8[idx % len(states_8)]
            _add_fact(f"o8-{idx}", f"species:{sp_id}", label=st, group="striae", aspect="relief")

        step = builder.evaluate_step(scope="genus:Ordinus")
        couplet = step["couplet"]
        self.assertIsNotNone(couplet)
        a_states = couplet["lead_a"]["states"]
        b_states = couplet["lead_b"]["states"]

        rules = rules_engine.get_compiled_rules()
        violations = rules.validate_split(
            couplet["char_id"],
            couplet["aspect"],
            couplet["group"],
            a_states,
            b_states,
            a_label=couplet["lead_a"]["label"],
            b_label=couplet["lead_b"]["label"],
        )
        self.assertEqual(violations, [])

        # Synonyms impressed+depressed and raised+elevated must stay together,
        # and impressed/excavated must never share a lead with raised/elevated.
        a_set, b_set = set(a_states), set(b_states)
        self.assertFalse({"impressed", "raised"} <= a_set)
        self.assertFalse({"impressed", "raised"} <= b_set)
        self.assertFalse("impressed" in a_set and "depressed" in b_set)
        self.assertFalse("raised" in a_set and "elevated" in b_set)

    def test_tightened_built_in_rules_cover_weak_strong_obsolete_distinct_armature_elevation_and_shallow(self):
        # 1. Newly tightened incompatible opposite pairs
        tight_pairs = (
            ("weak", "strong", "moderate", "development"),
            ("obsolete", "distinct", "moderate", "visibility"),
            ("unarmed", "sharp", "crenulate", "armature"),
            ("unarmed", "horn", "granulate", "armature"),
            ("dorsally directed", "ventrally directed", "horizontal", "orientation"),
            ("anteriorly directed", "posteriorly directed", "erect", "orientation"),
        )
        for idx, (left, right, middle, aspect) in enumerate(tight_pairs, start=1):
            genus = f"Tightopp{idx}"
            sp_ids = self._make_species(f"TOPP{idx}", 8, genus=genus)
            vals = [left, left, right, right, middle, middle, middle, middle]
            for s_idx, (sp_id, val) in enumerate(zip(sp_ids, vals), start=1):
                _add_fact(f"topp-{idx}-{s_idx}", f"species:{sp_id}", label=val, group="elytra", aspect=aspect)
            with self.subTest(pair=(left, right), aspect=aspect):
                step = builder.evaluate_step(scope=f"genus:{genus}")
                couplet = step["couplet"]
                self.assertIsNotNone(couplet)
                a_set = set(couplet["lead_a"]["states"])
                b_set = set(couplet["lead_b"]["states"])
                self.assertFalse({left, right} <= a_set)
                self.assertFalse({left, right} <= b_set)

        # 2. elevation stays synonymous with raised / elevated (never split across opposite leads)
        sp_syn = self._make_species("ELEV", 6, genus="Elevatus")
        for idx, (sp_id, val) in enumerate(
            zip(sp_syn, ["raised", "raised", "elevation", "elevation", "impressed", "impressed"]),
            start=1,
        ):
            _add_fact(f"elev-{idx}", f"species:{sp_id}", label=val, group="striae", aspect="relief")
        res_elev = builder.evaluate_step(scope="genus:Elevatus")
        self.assertIsNotNone(res_elev["couplet"])
        a_el = set(res_elev["couplet"]["lead_a"]["states"])
        b_el = set(res_elev["couplet"]["lead_b"]["states"])
        self.assertFalse("raised" in a_el and "elevation" in b_el)
        self.assertFalse("elevation" in a_el and "raised" in b_el)

        # 3. shallow is ordered in relief tier 1 (never paired with raised across flat)
        sp_sh = self._make_species("SHAL", 8, genus="Shallowus")
        for idx, (sp_id, val) in enumerate(
            zip(sp_sh, ["shallow", "shallow", "raised", "raised", "flat", "flat", "flat", "flat"]),
            start=1,
        ):
            _add_fact(f"sh-{idx}", f"species:{sp_id}", label=val, group="striae", aspect="relief")
        res_sh = builder.evaluate_step(scope="genus:Shallowus")
        self.assertIsNotNone(res_sh["couplet"])
        a_sh = set(res_sh["couplet"]["lead_a"]["states"])
        b_sh = set(res_sh["couplet"]["lead_b"]["states"])
        self.assertFalse({"shallow", "raised"} <= a_sh)
        self.assertFalse({"shallow", "raised"} <= b_sh)

    def test_macro_size_measurements_auto_derive_ratios_and_comparisons_while_keeping_small_ratios(self):
        # Seed 4 synthetic species with ONLY derived ratio & comparison records (no raw pronotum/elytra mm facts!)
        # plus a microscopic antennal club ratio that must stay directly enterable in Antenna.
        sp_ids = self._make_species("MEAS", 4, genus="Mensurus")
        records = [
            # sp_id, pron_ratio, pron_cmp, ely_ratio, decl_ratio, ely_vs_pron_len, ely_vs_pron_wid, club_ratio
            (sp_ids[0], "1.2", "pronotum length > pronotum width", "1.6", "0.35", "elytra length > pronotum length", "elytra width > pronotum width", "1.4"),
            (sp_ids[1], "1.2", "pronotum length > pronotum width", "2.1", "0.55", "elytra length > pronotum length", "elytra width = pronotum width", "1.8"),
            (sp_ids[2], "0.8", "pronotum length < pronotum width", "1.6", "0.35", "elytra length = pronotum length", "elytra width < pronotum width", "1.4"),
            (sp_ids[3], "0.8", "pronotum length < pronotum width", "2.1", "0.55", "elytra length > pronotum length", "elytra width = pronotum width", "1.8"),
        ]
        for idx, (sp_id, pr, pcmp, er, dr, elp, ewp, cr) in enumerate(records, start=1):
            subj = f"species:{sp_id}"
            _add_fact(f"mr-pr-{idx}", subj, predicate="has_character_value", label=pr, group="pronotum", region="thorax", aspect="ratio")
            _add_fact(f"mr-pc-{idx}", subj, predicate="has_comparison", label=pcmp, group="pronotum", region="thorax", aspect="comparison")
            _add_fact(f"mr-er-{idx}", subj, predicate="has_character_value", label=er, group="elytra", region="elytra", aspect="ratio")
            _add_fact(f"mr-dr-{idx}", subj, predicate="has_character_value", label=dr, group="elytral declivity", region="elytra", aspect="ratio")
            _add_fact(f"mr-el-{idx}", subj, predicate="has_comparison", label=elp, group="elytra", region="elytra", aspect="comparison")
            _add_fact(f"mr-ew-{idx}", subj, predicate="has_comparison", label=ewp, group="elytra", region="elytra", aspect="comparison")
            _add_fact(f"mr-cr-{idx}", subj, predicate="has_character_value", label=cr, group="antennal club", region="antenna", aspect="ratio")

        # Initial root step exposes macro Size measurement metadata and suppresses manual macro ratios
        root = builder.evaluate_step(scope="genus:Mensurus", include_matrix=True)
        size_ids = {item["char_id"] for item in root["size_measurements"]}
        self.assertEqual(
            size_ids,
            {
                "val:pronotum|length",
                "val:pronotum|width",
                "val:elytra|length",
                "val:elytra|width",
                "val:elytral declivity|length",
            },
        )
        matrix_by_id = {c["char_id"]: c for c in root["matrix_characters"]}
        self.assertNotIn("val:pronotum|ratio", matrix_by_id)
        self.assertNotIn("val:elytra|ratio", matrix_by_id)
        self.assertNotIn("val:elytral declivity|ratio", matrix_by_id)
        self.assertIn("val:antennal club|ratio", matrix_by_id)
        self.assertEqual(matrix_by_id["val:antennal club|ratio"]["region_key"], "antenna")

        # Enter Pronotum length 1.2 mm + Pronotum width 1.0 mm -> auto-derives ratio 1.2 and length > width
        step_pron = builder.evaluate_step(
            scope="genus:Mensurus",
            observations=[
                {"char_id": "val:pronotum|length", "kind": "numeric", "op": "eq", "value": 1.2, "source": "matrix"},
                {"char_id": "val:pronotum|width", "kind": "numeric", "op": "eq", "value": 1.0, "source": "matrix"},
            ],
        )
        derived_by_id = {item["char_id"]: item for item in step_pron["derived_ratios"]}
        self.assertIn("val:pronotum|ratio", derived_by_id)
        self.assertEqual(derived_by_id["val:pronotum|ratio"]["value"], 1.2)
        self.assertIn("cmp:pronotum length|pronotum width", derived_by_id)
        self.assertEqual(
            derived_by_id["cmp:pronotum length|pronotum width"]["display_value"],
            "pronotum length > pronotum width",
        )
        # Raw observations preserved without duplicating derived entries as user chips
        self.assertEqual([o["char_id"] for o in step_pron["observations"]], ["val:pronotum|length", "val:pronotum|width"])
        # Matching species (MEAS-1 and MEAS-2) narrow cleanly and guided key does not re-ask pronotum ratio/cmp
        self.assertEqual({c["species_id"] for c in step_pron["candidates"]}, {"MEAS-1", "MEAS-2"})
        if step_pron["couplet"] is not None:
            self.assertNotIn(
                step_pron["couplet"]["char_id"],
                {"val:pronotum|ratio", "cmp:pronotum length|pronotum width"},
            )

        # Add Elytra length 2.0 mm, Elytra width 1.25 mm, Declivity length 0.7 mm -> converges on MEAS-1!
        step_full = builder.evaluate_step(
            scope="genus:Mensurus",
            observations=[
                {"char_id": "val:pronotum|length", "kind": "numeric", "op": "eq", "value": 1.2, "source": "matrix"},
                {"char_id": "val:pronotum|width", "kind": "numeric", "op": "eq", "value": 1.0, "source": "matrix"},
                {"char_id": "val:elytra|length", "kind": "numeric", "op": "eq", "value": 2.0, "source": "matrix"},
                {"char_id": "val:elytra|width", "kind": "numeric", "op": "eq", "value": 1.25, "source": "matrix"},
                {"char_id": "val:elytral declivity|length", "kind": "numeric", "op": "eq", "value": 0.7, "source": "matrix"},
            ],
        )
        full_derived = {item["char_id"]: item for item in step_full["derived_ratios"]}
        self.assertEqual(full_derived["val:elytra|ratio"]["value"], 1.6)
        self.assertEqual(full_derived["val:elytral declivity|ratio"]["value"], 0.35)
        self.assertEqual(
            full_derived["cmp:elytra length|pronotum length"]["display_value"],
            "elytra length > pronotum length",
        )
        self.assertEqual(
            full_derived["cmp:elytra width|pronotum width"]["display_value"],
            "elytra width > pronotum width",
        )
        self.assertIsNotNone(step_full["top_match"])
        self.assertEqual(step_full["top_match"]["species_id"], "MEAS-1")

        # Removing Pronotum width immediately drops pronotum ratio & comparison derivations
        step_drop = builder.evaluate_step(
            scope="genus:Mensurus",
            observations=[
                {"char_id": "val:pronotum|length", "kind": "numeric", "op": "eq", "value": 1.2, "source": "matrix"},
            ],
        )
        self.assertEqual(step_drop["derived_ratios"], [])
        self.assertEqual(step_drop["remaining_count"], 4)


class KeyLogicRulesUiAndAccessTests(PageBehaviourCase):
    """Verify strict superuser-only gating, CRUD, cache invalidation, audit endpoint, and CLI audit."""

    def setUp(self):
        super().setUp()
        cache.clear()
        builder.clear_local_cache()
        builder.register_signals()
        rules_engine.ensure_default_key_rules(restore_inactive=True)
        KnowledgeRelease.objects.create(version="v0.0-synth-ui")

        self.predictor = User.objects.create_user("keyrules-pred", password="pw")
        AreaGrant.objects.create(user=self.predictor, area=areas.PREDICTIONS)

        self.key_holder = User.objects.create_user("keyrules-aikey", password="pw")
        AreaGrant.objects.create(user=self.key_holder, area="ai_key")
        AreaGrant.objects.create(user=self.key_holder, area=areas.PREDICTIONS)

        self.sample_rule = KeyLogicRule.objects.filter(slug="incompat-sparse-dense").first()
        self.assertIsNotNone(self.sample_rule)

    def test_upload_predictions_row_visible_only_to_superuser(self):
        pred_url = reverse("upload_predictions")

        for actor in (self.predictor, self.key_holder):
            self.client.force_login(actor)
            resp = self.client.get(pred_url)
            self.assertEqual(resp.status_code, 200)
            html = resp.content.decode("utf-8")
            self.assertNotIn('data-testid="open-key-logic-rules"', html)
            self.assertNotIn("Identification key logic rules", html)

        self.client.force_login(self.superuser)
        resp_su = self.client.get(pred_url)
        self.assertEqual(resp_su.status_code, 200)
        html_su = resp_su.content.decode("utf-8")
        self.assertIn('data-testid="open-key-logic-rules"', html_su)
        self.assertIn("Identification key logic rules", html_su)
        self.assertIn(reverse("ai_key_rules"), html_su)

    def test_all_six_key_rules_endpoints_strictly_require_superuser(self):
        endpoints = (
            ("GET", reverse("ai_key_rules")),
            ("POST", reverse("ai_key_rule_save")),
            ("POST", reverse("ai_key_rule_toggle", args=[self.sample_rule.id])),
            ("POST", reverse("ai_key_rule_delete", args=[self.sample_rule.id])),
            ("POST", reverse("ai_key_rules_restore_defaults")),
            ("POST", reverse("ai_key_rules_audit")),
        )

        # Anonymous visitor denied on every endpoint
        for method, url in endpoints:
            resp = self.client.get(url) if method == "GET" else self.client.post(url, {})
            self.assertRedirectsToLogin(resp)

        # Basic user, PREDICTIONS holder, legacy ai_key+PREDICTIONS holder, and staff ALL denied
        for actor in (self.user, self.predictor, self.key_holder, self.staff):
            self.client.force_login(actor)
            for method, url in endpoints:
                with self.subTest(actor=actor.username, method=method, url=url):
                    resp = self.client.get(url) if method == "GET" else self.client.post(url, {})
                    self.assertIn(resp.status_code, (302, 403))
                    if resp.status_code == 302:
                        self.assertIn(reverse("login"), resp["Location"])
            # Identification key endpoints and tab are ALSO superuser-only for the same non-superusers
            self.assertEqual(self.client.get(reverse("ai_key")).status_code, 403)
            self.assertEqual(self.client.post(reverse("ai_key_step"), "{}", content_type="application/json").status_code, 403)
            self.assertEqual(self.client.get(reverse("ai_key_tree")).status_code, 403)

        # Superuser allowed on GET page and section maps to AI identification -> Data tab
        self.client.force_login(self.superuser)
        page = self.client.get(reverse("ai_key_rules"))
        self.assertEqual(page.status_code, 200)
        html = page.content.decode("utf-8")
        self.assertIn('data-testid="key-logic-rules-page"', html)
        self.assertIn('data-testid="key-audit-drawer"', html)
        # Collapsed by default: opening <details> tag must NOT carry "open"
        drawer_start = html.index('id="key-audit-drawer"')
        drawer_tag = html[html.rfind("<details", 0, drawer_start) : html.index(">", drawer_start) + 1]
        self.assertNotIn(" open", drawer_tag)

        section, tab = site_sections.find(reverse("ai_key_rules"))
        self.assertEqual((section.key, tab.key), ("ai", "predictions"))

    def test_crud_toggle_restore_defaults_and_cache_invalidation(self):
        self.client.force_login(self.superuser)
        ver_0 = builder.get_key_version()

        # 1. Create custom rule via POST save
        resp_create = self.client.post(
            reverse("ai_key_rule_save"),
            {
                "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
                "title": "Synthetic custom pair",
                "character_pattern": "*texture*",
                "side_a": "velvety",
                "side_b": "glassy",
                "note": "Synthetic custom test rule.",
                "active": "1",
            },
        )
        self.assertEqual(resp_create.status_code, 302)
        custom = KeyLogicRule.objects.get(title="Synthetic custom pair")
        self.assertFalse(custom.is_default)
        self.assertEqual(custom.terms, {"side_a": ["velvety"], "side_b": ["glassy"]})
        self.assertEqual(custom.updated_by, self.superuser)
        ver_1 = builder.get_key_version()
        self.assertNotEqual(ver_1, ver_0)

        # 2. Edit custom rule
        resp_edit = self.client.post(
            reverse("ai_key_rule_save"),
            {
                "rule_id": str(custom.id),
                "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
                "title": "Synthetic custom pair edited",
                "character_pattern": "*texture*",
                "side_a": "velvety, powdery",
                "side_b": "glassy",
                "active": "1",
            },
        )
        self.assertEqual(resp_edit.status_code, 302)
        custom.refresh_from_db()
        self.assertEqual(custom.title, "Synthetic custom pair edited")
        self.assertEqual(custom.terms["side_a"], ["velvety", "powdery"])
        ver_2 = builder.get_key_version()
        self.assertNotEqual(ver_2, ver_1)

        # 3. Toggle built-in rule off, then restore defaults without touching custom rule
        resp_toggle = self.client.post(reverse("ai_key_rule_toggle", args=[self.sample_rule.id]))
        self.assertEqual(resp_toggle.status_code, 302)
        self.sample_rule.refresh_from_db()
        self.assertFalse(self.sample_rule.active)
        ver_3 = builder.get_key_version()
        self.assertNotEqual(ver_3, ver_2)

        resp_restore = self.client.post(reverse("ai_key_rules_restore_defaults"))
        self.assertEqual(resp_restore.status_code, 302)
        self.sample_rule.refresh_from_db()
        self.assertTrue(self.sample_rule.active)
        self.assertTrue(KeyLogicRule.objects.filter(pk=custom.id).exists())

        # 4. Validation rejects invalid blocked_term catch-all with empty terms
        resp_bad = self.client.post(
            reverse("ai_key_rule_save"),
            json.dumps(
                {
                    "rule_type": KeyLogicRule.RuleType.BLOCKED_TERM,
                    "title": "Invalid wildcard block",
                    "character_pattern": "*",
                    "terms": [],
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(resp_bad.status_code, 400)
        self.assertFalse(resp_bad.json()["ok"])

        # 5. Delete custom rule bumps key version
        ver_4 = builder.get_key_version()
        resp_del = self.client.post(reverse("ai_key_rule_delete", args=[custom.id]))
        self.assertEqual(resp_del.status_code, 302)
        self.assertFalse(KeyLogicRule.objects.filter(pk=custom.id).exists())
        self.assertNotEqual(builder.get_key_version(), ver_4)

    def test_live_audit_endpoint_and_cli_audit_command_report_zero_violations(self):
        # Seed synthetic taxa with multi-state density + synonyms
        for idx, (st_dens, st_arr) in enumerate(
            [
                ("sparse", "rows"),
                ("sparse", "seriate"),
                ("moderate", "rows"),
                ("dense", "confused"),
                ("abundant", "confused"),
                ("abundant", "irregular"),
            ],
            start=1,
        ):
            sp_id = f"AUD-{idx}"
            make_taxon(
                valid_species_id=sp_id,
                scientific_name=f"Auditus synth{idx}",
                genus="Auditus",
                tribe="Auditini",
                subfamily="Auditinae",
            )
            _add_fact(f"aud-d-{idx}", f"species:{sp_id}", label=st_dens, group="elytra", aspect="puncture density")
            _add_fact(f"aud-a-{idx}", f"species:{sp_id}", label=st_arr, group="elytra", aspect="arrangement")

        self.client.force_login(self.superuser)
        resp = self.client.post(
            reverse("ai_key_rules_audit"),
            json.dumps({"scope": "genus:Auditus"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["violation_count"], 0)
        self.assertEqual(payload["violations"], [])
        self.assertEqual(payload["total_categorical_characters"], 2)
        self.assertEqual(payload["valid_splits"], 2)
        self.assertGreaterEqual(len(payload["multi_state_leads"]), 1)
        self.assertGreaterEqual(payload["active_rule_count"], len(rules_engine.DEFAULT_KEY_LOGIC_RULES))

        # CLI management command under --strict exits cleanly with 0 violations
        stdout = StringIO()
        call_command("audit_key_logic", "--scope", "genus:Auditus", "--strict", stdout=stdout)
        self.assertIn("0 violations", stdout.getvalue())


class KeyLogicRulesStaticGuardTests(SimpleTestCase):
    """Static checks for zero prose dashes, no inline SVGs, no focus overrides, and clean UI copy."""

    def test_zero_prose_dashes_across_key_and_logic_rules_files(self):
        html_files = (
            ROOT / "templates" / "beetles" / "key_logic_rules.html",
            ROOT / "templates" / "beetles" / "taxonomy_key.html",
            ROOT / "templates" / "beetles" / "upload_predictions.html",
        )
        for path in html_files:
            text = path.read_text(encoding="utf-8")
            with self.subTest(file=path.name):
                for forbidden in ("\u2014", "&mdash;", "\u2013", "&ndash;", " - "):
                    self.assertNotIn(forbidden, text, f"Forbidden dash {forbidden!r} in {path.name}")
                self.assertNotIn("<svg", text)
                self.assertNotIn("outline-none", text)
                self.assertNotIn("outline-hidden", text)
                self.assertNotIn("focus:ring", text)

        js_path = ROOT / "static" / "js" / "taxonomy_key.js"
        js_text = js_path.read_text(encoding="utf-8")
        for forbidden in ("\u2014", "&mdash;", "\u2013", "&ndash;"):
            self.assertNotIn(forbidden, js_text)
        for match in re.finditer(r'"([^"]*)"|\'([^\']*)\'', js_text):
            literal = match.group(1) if match.group(1) is not None else match.group(2)
            self.assertNotIn(" - ", literal, f"Spaced hyphen in taxonomy_key.js: {literal!r}")

        py_files = (
            ROOT / "beetles_app" / "knowledge_key_rules.py",
            ROOT / "beetles_app" / "knowledge_key_rules_views.py",
            ROOT / "beetles_app" / "management" / "commands" / "audit_key_logic.py",
        )
        for path in py_files:
            src = path.read_text(encoding="utf-8")
            with self.subTest(file=path.name):
                for forbidden in ("\u2014", "&mdash;", "\u2013", "&ndash;"):
                    self.assertNotIn(forbidden, src, f"Forbidden dash {forbidden!r} in {path.name}")
                for node in ast.walk(ast.parse(src)):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str):
                        self.assertNotIn(" - ", node.value, f"Spaced hyphen in {path.name}: {node.value!r}")
