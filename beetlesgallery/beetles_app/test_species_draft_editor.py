"""
Tests for the inline species & synonym draft editor (PR-T3):
- Permission isolation (only SPECIES admins / superusers may mutate; FACTS-only and basic users get 403)
- Single-writer draft lock, 409 conflicts, superuser force-discard, and expired draft takeover
- Staging all 5 operations without mutating live Taxon/Synonym until publish
- Blast-radius calculation (active Beetles ROIs and active KnowledgeFact rows)
- Atomic publish: DB updates, preserved Beetles links, exact CSV headers, archive versioning,
  SpeciesVersionLog audit trail, round-trip through migrate_taxonomy_to_db, and cache invalidation.
"""
import csv
import io
import json
import os
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import areas
from beetlesgallery.beetles_app.context_processors import (
    SPECIES_REF_LATEST_CACHE_KEY,
    get_latest_taxon_updated_at,
)
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    KnowledgeConflict,
    KnowledgeDescription,
    KnowledgeEdit,
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeKey,
    KnowledgeSource,
    KnowledgeTaxon,
    SpeciesDraftChange,
    SpeciesDraftSession,
    SpeciesFeaturedImage,
    SpeciesVersionLog,
    Synonym,
    Taxon,
    TaxonAssignment,
)
from beetlesgallery.beetles_app.species_draft import (
    DESCRIBED_NAMES_COLUMNS,
    VALID_SPECIES_COLUMNS,
    review_draft,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_taxon
from beetlesgallery.beetles_app.views import TAXONOMY_BROWSER_CACHE_KEY

User = get_user_model()


class SpeciesDraftTestBase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.species_admin_a = User.objects.create_user("species-admin-a", password="pw")
        AreaGrant.objects.create(user=self.species_admin_a, area=areas.SPECIES)

        self.species_admin_b = User.objects.create_user("species-admin-b", password="pw")
        AreaGrant.objects.create(user=self.species_admin_b, area=areas.SPECIES)

        self.facts_only = User.objects.create_user("facts-only-editor", password="pw")
        AreaGrant.objects.create(user=self.facts_only, area=areas.FACTS)

        self.basic_user = User.objects.create_user("basic-viewer", password="pw")

        self.t1 = make_taxon(
            valid_species_id="100",
            scientific_name="Alpha beta",
            scientific_name_authority="AuthorA, 1901",
            subfamily="Testinae",
            tribe="Testini",
            subtribe="",
            genus="Alpha",
            species="beta",
            subspecies="",
            authority="AuthorA",
            authority_year="1901",
            original_genus="Oldalpha",
        )
        self.t2 = make_taxon(
            valid_species_id="200",
            scientific_name="Gamma delta",
            scientific_name_authority="AuthorB, 1922",
            subfamily="Testinae",
            tribe="Gammini",
            subtribe="",
            genus="Gamma",
            species="delta",
            subspecies="",
            authority="AuthorB",
            authority_year="1922",
            original_genus="Gamma",
        )
        self.syn1 = Synonym.objects.create(
            taxon=self.t1,
            name_id="500",
            described_scientific_name="Oldalpha beta",
            described_scientific_name_authority="AuthorA, 1901",
            genus="Oldalpha",
            species="beta",
            subspecies="",
            authority="AuthorA",
            year="1901",
        )
        self.syn2 = Synonym.objects.create(
            taxon=self.t1,
            name_id="501",
            described_scientific_name="Pseudoalpha beta",
            described_scientific_name_authority="AuthorC, 1933",
            genus="Pseudoalpha",
            species="beta",
            subspecies="",
            authority="AuthorC",
            year="1933",
        )

    def post_json(self, url_name, payload=None, kwargs=None):
        return self.client.post(
            reverse(url_name, kwargs=kwargs),
            data=json.dumps(payload or {}),
            content_type="application/json",
        )


class SpeciesDraftPermissionTests(SpeciesDraftTestBase):
    def test_species_switch_is_never_requestable(self):
        self.assertNotIn(areas.SPECIES, areas.requestable())

    def test_anonymous_user_redirected_to_login(self):
        for name, method, kwargs in (
            ("species_draft_status", "get", None),
            ("species_draft_stage", "post", None),
            ("species_draft_unstage", "post", {"change_id": 1}),
            ("species_draft_discard", "post", None),
            ("species_draft_publish", "post", None),
        ):
            url = reverse(name, kwargs=kwargs)
            res = self.client.get(url) if method == "get" else self.client.post(url)
            self.assertRedirectsToLogin(res)

    def test_basic_and_facts_only_editors_blocked_from_mutations_and_leak_nothing(self):
        # Stage a change as species_admin_a first so there is sensitive lock/draft state in DB
        self.client.force_login(self.species_admin_a)
        res = self.post_json("species_draft_stage", {
            "kind": "edit_species",
            "target_id": "100",
            "fields": {"tribe": "Renamedini"},
        })
        self.assertEqual(res.status_code, 200)
        change_id = res.json()["change"]["id"]

        for user in (self.basic_user, self.facts_only, self.staff):
            self.client.force_login(user)

            st = self.client.get(reverse("species_draft_status"))
            self.assertEqual(st.status_code, 200)
            self.assertEqual(st.json(), {"can_edit_species": False})

            for name, kwargs, body in (
                ("species_draft_stage", None, {"kind": "edit_species", "target_id": "100", "fields": {"tribe": "X"}}),
                ("species_draft_unstage", {"change_id": change_id}, {}),
                ("species_draft_discard", None, {}),
                ("species_draft_publish", None, {"note": "Unauthorized"}),
            ):
                resp = self.post_json(name, body, kwargs=kwargs)
                self.assertEqual(resp.status_code, 403, f"{user.username} should get 403 on {name}")

    def test_species_admin_and_superuser_have_access(self):
        for user in (self.species_admin_a, self.superuser):
            self.client.force_login(user)
            res = self.client.get(reverse("species_draft_status"))
            self.assertEqual(res.status_code, 200)
            self.assertTrue(res.json()["can_edit_species"])

    def test_taxonomy_browser_mounts_species_draft_script(self):
        self.client.force_login(self.superuser)
        res = self.client.get(reverse("taxonomy_browser") + "?edit=1")
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()
        self.assertIn("js/species_draft.js", html)


class SpeciesDraftLockTests(SpeciesDraftTestBase):
    def test_single_writer_lock_blocks_second_admin_until_discard(self):
        self.client.force_login(self.species_admin_a)
        stage_res = self.post_json("species_draft_stage", {
            "kind": "edit_species",
            "target_id": "100",
            "fields": {"tribe": "Updatedini"},
        })
        self.assertEqual(stage_res.status_code, 200)
        change_id = stage_res.json()["change"]["id"]

        # Admin B sees the lock and gets 409 on all write endpoints
        self.client.force_login(self.species_admin_b)
        st = self.client.get(reverse("species_draft_status")).json()
        self.assertTrue(st["can_edit_species"])
        self.assertFalse(st["is_mine"])
        self.assertEqual(st["locked_by"], "species-admin-a")
        self.assertEqual(len(st["changes"]), 1)

        r_stage = self.post_json("species_draft_stage", {
            "kind": "edit_species", "target_id": "200", "fields": {"tribe": "Otherini"},
        })
        self.assertEqual(r_stage.status_code, 409)
        self.assertEqual(r_stage.json()["locked_by"], "species-admin-a")
        self.assertIn("locked", r_stage.json()["error"].lower())

        self.assertEqual(
            self.post_json("species_draft_unstage", kwargs={"change_id": change_id}).status_code,
            409,
        )
        self.assertEqual(self.post_json("species_draft_discard").status_code, 409)
        self.assertEqual(self.post_json("species_draft_publish", {"note": "Hijack"}).status_code, 409)

        # Admin A discards -> frees lock -> Admin B can now stage
        self.client.force_login(self.species_admin_a)
        disc = self.post_json("species_draft_discard")
        self.assertEqual(disc.status_code, 200)
        self.assertTrue(disc.json()["discarded"])
        self.assertEqual(SpeciesDraftSession.objects.count(), 0)

        self.client.force_login(self.species_admin_b)
        r_stage_b = self.post_json("species_draft_stage", {
            "kind": "edit_species", "target_id": "200", "fields": {"tribe": "Otherini"},
        })
        self.assertEqual(r_stage_b.status_code, 200)
        self.assertTrue(r_stage_b.json()["status"]["is_mine"])

    def test_superuser_can_force_discard_abandoned_draft(self):
        self.client.force_login(self.species_admin_a)
        self.post_json("species_draft_stage", {
            "kind": "edit_species", "target_id": "100", "fields": {"tribe": "Abandini"},
        })

        self.client.force_login(self.superuser)
        # Without force=True, superuser still gets 409 safety guard
        self.assertEqual(self.post_json("species_draft_discard", {"force": False}).status_code, 409)
        # With force=True, superuser clears the lock
        res = self.post_json("species_draft_discard", {"force": True})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["discarded"])
        self.assertEqual(SpeciesDraftSession.objects.count(), 0)

    def test_expired_draft_can_be_taken_over_by_another_species_admin(self):
        self.client.force_login(self.species_admin_a)
        self.post_json("species_draft_stage", {
            "kind": "edit_species", "target_id": "100", "fields": {"tribe": "Staleini"},
        })
        old_time = timezone.now() - timedelta(minutes=SpeciesDraftSession.LOCK_TIMEOUT_MINUTES + 5)
        SpeciesDraftSession.objects.update(updated_at=old_time)

        self.client.force_login(self.species_admin_b)
        res = self.post_json("species_draft_stage", {
            "kind": "edit_species", "target_id": "200", "fields": {"tribe": "Freshini"},
        })
        self.assertEqual(res.status_code, 200)
        session = SpeciesDraftSession.objects.get()
        self.assertEqual(session.editor, self.species_admin_b)
        self.assertEqual(session.changes.count(), 1)
        self.assertEqual(session.changes.first().target_id, "200")

    def test_unstaging_last_change_releases_lock(self):
        self.client.force_login(self.species_admin_a)
        res = self.post_json("species_draft_stage", {
            "kind": "edit_species", "target_id": "100", "fields": {"tribe": "Tempini"},
        })
        cid = res.json()["change"]["id"]

        un = self.post_json("species_draft_unstage", kwargs={"change_id": cid})
        self.assertEqual(un.status_code, 200)
        self.assertEqual(SpeciesDraftSession.objects.count(), 0)
        self.assertIsNone(un.json()["status"]["locked_by"])


class SpeciesDraftStagingTests(SpeciesDraftTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.species_admin_a)

    def test_staging_all_five_operations_does_not_mutate_live_tables(self):
        # 1. edit_species
        r1 = self.post_json("species_draft_stage", {
            "kind": "edit_species",
            "target_id": "100",
            "fields": {"scientific_name": "Alpha betamax", "tribe": "Betini"},
        })
        self.assertEqual(r1.status_code, 200)

        # 2. add_species (auto-generated numeric ID -> "201")
        r2 = self.post_json("species_draft_stage", {
            "kind": "add_species",
            "fields": {
                "scientific_name": "Nova species",
                "subfamily": "Testinae",
                "tribe": "Novini",
                "genus": "Nova",
                "species": "species",
                "authority": "AuthorN",
                "authority_year": "2026",
            },
        })
        self.assertEqual(r2.status_code, 200)
        new_species_id = r2.json()["change"]["target_id"]
        self.assertEqual(new_species_id, "201")

        # 3. add_synonym (on existing species AND on newly staged species)
        r3a = self.post_json("species_draft_stage", {
            "kind": "add_synonym",
            "valid_species_id": "100",
            "fields": {"described_scientific_name": "Protoalpha beta", "genus": "Protoalpha", "species": "beta"},
        })
        self.assertEqual(r3a.status_code, 200)
        self.assertEqual(r3a.json()["change"]["target_id"], "502")

        r3b = self.post_json("species_draft_stage", {
            "kind": "add_synonym",
            "valid_species_id": new_species_id,
            "fields": {"described_scientific_name": "Veteranova species"},
        })
        self.assertEqual(r3b.status_code, 200)
        self.assertEqual(r3b.json()["change"]["target_id"], "503")

        # 4. edit_synonym
        r4 = self.post_json("species_draft_stage", {
            "kind": "edit_synonym",
            "target_id": "500",
            "fields": {"described_scientific_name": "Oldalpha beta-corrected", "year": "1902"},
        })
        self.assertEqual(r4.status_code, 200)

        # 5. delete_synonym
        r5 = self.post_json("species_draft_stage", {
            "kind": "delete_synonym",
            "target_id": "501",
        })
        self.assertEqual(r5.status_code, 200)

        # Live Taxon and Synonym MUST remain completely untouched before publish
        self.t1.refresh_from_db()
        self.assertEqual(self.t1.scientific_name, "Alpha beta")
        self.assertEqual(self.t1.tribe, "Testini")
        self.assertEqual(Taxon.objects.count(), 2)
        self.assertEqual(Synonym.objects.count(), 2)
        self.syn1.refresh_from_db()
        self.assertEqual(self.syn1.described_scientific_name, "Oldalpha beta")
        self.assertTrue(Synonym.objects.filter(name_id="501").exists())

        self.assertEqual(SpeciesDraftChange.objects.count(), 6)

    def test_validation_guards_and_disallowed_operations(self):
        # Blank required fields on edit_species
        r = self.post_json("species_draft_stage", {
            "kind": "edit_species",
            "target_id": "100",
            "fields": {"scientific_name": ""},
        })
        self.assertEqual(r.status_code, 400)

        # Duplicate custom ID on add_species
        r_dup = self.post_json("species_draft_stage", {
            "kind": "add_species",
            "target_id": "100",
            "fields": {"scientific_name": "Dup sp", "genus": "Dup", "subfamily": "Testinae"},
        })
        self.assertEqual(r_dup.status_code, 400)

        # Blank described_scientific_name on add_synonym
        r_syn = self.post_json("species_draft_stage", {
            "kind": "add_synonym",
            "valid_species_id": "100",
            "fields": {"described_scientific_name": "   "},
        })
        self.assertEqual(r_syn.status_code, 400)

        # Unsupported kind (deleting a Taxon is intentionally disallowed)
        r_del_sp = self.post_json("species_draft_stage", {
            "kind": "delete_species",
            "target_id": "100",
        })
        self.assertEqual(r_del_sp.status_code, 400)

        # No leftover empty session after rejected validation
        self.assertEqual(SpeciesDraftSession.objects.count(), 0)

    def test_coalescing_and_cascading_unstage(self):
        # Two edits to same species coalesce; reverting to live removes the change
        self.post_json("species_draft_stage", {
            "kind": "edit_species", "target_id": "100", "fields": {"tribe": "Firstini"},
        })
        self.post_json("species_draft_stage", {
            "kind": "edit_species", "target_id": "100", "fields": {"tribe": "Secondini"},
        })
        self.assertEqual(SpeciesDraftChange.objects.count(), 1)
        self.assertEqual(SpeciesDraftChange.objects.get().after["tribe"], "Secondini")

        rev = self.post_json("species_draft_stage", {
            "kind": "edit_species", "target_id": "100", "fields": {"tribe": "Testini"},
        })
        self.assertEqual(rev.status_code, 200)
        self.assertTrue(rev.json()["noop"])
        self.assertEqual(SpeciesDraftSession.objects.count(), 0)

        # Unstaging a newly added species also unstages synonyms attached to it
        r_sp = self.post_json("species_draft_stage", {
            "kind": "add_species",
            "target_id": "NEW-9",
            "fields": {"scientific_name": "Temp sp", "genus": "Temp", "subfamily": "Testinae"},
        })
        sp_change_id = r_sp.json()["change"]["id"]
        self.post_json("species_draft_stage", {
            "kind": "add_synonym",
            "valid_species_id": "NEW-9",
            "fields": {"described_scientific_name": "Oldtemp sp"},
        })
        self.assertEqual(SpeciesDraftChange.objects.count(), 2)

        un = self.post_json("species_draft_unstage", kwargs={"change_id": sp_change_id})
        self.assertEqual(un.status_code, 200)
        self.assertEqual(len(un.json()["removed_ids"]), 2)
        self.assertEqual(SpeciesDraftChange.objects.count(), 0)
        self.assertEqual(SpeciesDraftSession.objects.count(), 0)


class SpeciesDraftBlastRadiusTests(SpeciesDraftTestBase):
    def test_blast_radius_counts_active_rois_and_active_facts_accurately(self):
        # t1: 3 active ROIs + 1 soft-deleted ROI; 2 active facts + 1 hidden fact
        make_beetle(taxon=self.t1, bbox="validated")
        make_beetle(taxon=self.t1, bbox="unvalidated")
        make_beetle(taxon=self.t1, bbox=None)
        deleted_roi = make_beetle(taxon=self.t1, bbox="unvalidated")
        deleted_roi.delete()

        KnowledgeFact.objects.create(
            fact_id="f-1", subject="species:100", section="hosts",
            predicate="has_host", label="HostA", statement="HostA", in_release=True,
        )
        KnowledgeFact.objects.create(
            fact_id="f-2", subject="species:100", section="places",
            predicate="occurs_in", label="PlaceA", statement="PlaceA", in_release=True,
        )
        KnowledgeFact.objects.create(
            fact_id="f-hidden", subject="species:100", section="places",
            predicate="occurs_in", label="OldPlace", statement="OldPlace", in_release=False,
        )

        # t2: 1 active ROI, 0 facts
        make_beetle(taxon=self.t2, bbox="validated")

        self.client.force_login(self.species_admin_a)
        self.post_json("species_draft_stage", {
            "kind": "edit_species", "target_id": "100", "fields": {"tribe": "Changedini"},
        })
        self.post_json("species_draft_stage", {
            "kind": "add_synonym",
            "valid_species_id": "100",
            "fields": {"described_scientific_name": "Extraalpha beta"},
        })
        self.post_json("species_draft_stage", {
            "kind": "edit_species", "target_id": "200", "fields": {"tribe": "Changedgammini"},
        })

        review = review_draft()
        self.assertEqual(review["changes_count"], 3)
        self.assertEqual(review["species_changes_count"], 2)
        self.assertEqual(review["synonym_changes_count"], 1)
        # Unique affected species total: 3 + 1 = 4 ROIs (not double-counted for species 100), 2 facts
        self.assertEqual(review["total_rois_affected"], 4)
        self.assertEqual(review["total_facts_affected"], 2)
        self.assertTrue(review["will_export_valid_species"])
        self.assertTrue(review["will_export_described_names"])

        by_kind_target = {(item["kind"], item["target_id"]): item for item in review["items"]}
        self.assertEqual(
            by_kind_target[("edit_species", "100")]["blast_radius"],
            {"specimen_rois": 3, "knowledge_facts": 2},
        )
        self.assertEqual(
            by_kind_target[("edit_species", "200")]["blast_radius"],
            {"specimen_rois": 1, "knowledge_facts": 0},
        )
        self.assertEqual(
            by_kind_target[("edit_species", "100")]["diffs"],
            [{"field": "tribe", "label": "Tribe", "before": "Testini", "after": "Changedini"}],
        )


class SpeciesDraftPublishTests(SpeciesDraftTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.species_admin_a)

    def _seed_initial_csvs(self):
        vs_initial = (
            "\ufeff" + ",".join(VALID_SPECIES_COLUMNS) + "\n"
            "100,Alpha beta,\"AuthorA, 1901\",Testinae,Testini,,Alpha,beta,,AuthorA,1901,Oldalpha\n"
            "200,Gamma delta,\"AuthorB, 1922\",Testinae,Gammini,,Gamma,delta,,AuthorB,1922,Gamma\n"
        ).encode("utf-8")
        dn_initial = (
            "\ufeff" + ",".join(DESCRIBED_NAMES_COLUMNS) + "\n"
            "500,100,Oldalpha beta,\"AuthorA, 1901\",Oldalpha,beta,,AuthorA,1901\n"
            "501,100,Pseudoalpha beta,\"AuthorC, 1933\",Pseudoalpha,beta,,AuthorC,1933\n"
        ).encode("utf-8")
        default_storage.save("reference/valid_species.csv", ContentFile(vs_initial))
        default_storage.save("reference/described_names.csv", ContentFile(dn_initial))
        return vs_initial, dn_initial

    def test_publish_requires_note_and_non_empty_draft(self):
        # Empty draft fails
        self.assertEqual(self.post_json("species_draft_publish", {"note": "Nothing staged"}).status_code, 400)

        # Stage a change, then try blank note
        self.post_json("species_draft_stage", {
            "kind": "edit_species", "target_id": "100", "fields": {"tribe": "Noteini"},
        })
        r_empty = self.post_json("species_draft_publish", {"note": "   "})
        self.assertEqual(r_empty.status_code, 400)
        self.assertIn("note", r_empty.json()["error"].lower())
        # Live DB still untouched
        self.t1.refresh_from_db()
        self.assertEqual(self.t1.tribe, "Testini")

    def test_publish_atomically_updates_db_exports_archives_logs_and_clears_caches(self):
        vs_initial, dn_initial = self._seed_initial_csvs()

        roi_existing = make_beetle(taxon=self.t1, bbox="validated")
        roi_pre_unlinked = make_beetle(depicts_valid_name_id="300", bbox="unvalidated")
        self.assertIsNone(roi_pre_unlinked.taxon)

        kg_taxon = KnowledgeTaxon.objects.create(subject="species:100", name="Alpha beta")

        # Warm both caches before publish
        cache.set(TAXONOMY_BROWSER_CACHE_KEY, ("stale_tree", "stale_map"), 600)
        get_latest_taxon_updated_at()
        self.assertIsNotNone(cache.get(SPECIES_REF_LATEST_CACHE_KEY))

        # Stage all 5 operations
        self.post_json("species_draft_stage", {
            "kind": "edit_species",
            "target_id": "100",
            "fields": {
                "scientific_name": "Alpha betaprime",
                "scientific_name_authority": "(AuthorA, 1901)",
                "tribe": "Newini",
            },
        })
        self.post_json("species_draft_stage", {
            "kind": "add_species",
            "target_id": "300",
            "fields": {
                "scientific_name": "Zeta novum",
                "scientific_name_authority": "AuthorZ, 2026",
                "subfamily": "Testinae",
                "tribe": "Zetini",
                "genus": "Zeta",
                "species": "novum",
                "authority": "AuthorZ",
                "authority_year": "2026",
                "original_genus": "Zeta",
            },
        })
        self.post_json("species_draft_stage", {
            "kind": "add_synonym",
            "valid_species_id": "300",
            "target_id": "600",
            "fields": {
                "described_scientific_name": "Oldzeta novum",
                "described_scientific_name_authority": "AuthorZ, 2026",
                "genus": "Oldzeta",
                "species": "novum",
                "authority": "AuthorZ",
                "year": "2026",
            },
        })
        self.post_json("species_draft_stage", {
            "kind": "edit_synonym",
            "target_id": "500",
            "fields": {"described_scientific_name": "Oldalpha betaprime", "year": "1902"},
        })
        self.post_json("species_draft_stage", {
            "kind": "delete_synonym",
            "target_id": "501",
        })

        pub = self.post_json("species_draft_publish", {"note": "Publish synthetic v2 taxonomy update"})
        self.assertEqual(pub.status_code, 200)
        body = pub.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["changes_count"], 5)

        # 1. Caches cleared
        self.assertIsNone(cache.get(TAXONOMY_BROWSER_CACHE_KEY))
        self.assertIsNone(cache.get(SPECIES_REF_LATEST_CACHE_KEY))

        # 2. Live DB updated & Beetles links preserved / synced
        self.t1.refresh_from_db()
        self.assertEqual(self.t1.scientific_name, "Alpha betaprime")
        self.assertEqual(self.t1.tribe, "Newini")

        t3 = Taxon.objects.get(valid_species_id="300")
        self.assertEqual(t3.scientific_name, "Zeta novum")
        self.assertEqual(t3.depth, 1)

        roi_existing.refresh_from_db()
        self.assertEqual(roi_existing.taxon_id, self.t1.pk)
        self.assertEqual(roi_existing.depicts_valid_name_id, "100")

        roi_pre_unlinked.refresh_from_db()
        self.assertEqual(roi_pre_unlinked.taxon_id, t3.pk)

        kg_taxon.refresh_from_db()
        self.assertEqual(kg_taxon.name, "Alpha betaprime")

        self.assertFalse(Synonym.objects.filter(name_id="501").exists())
        self.assertEqual(Synonym.objects.get(name_id="500").described_scientific_name, "Oldalpha betaprime")
        syn_new = Synonym.objects.get(name_id="600")
        self.assertEqual(syn_new.taxon_id, t3.pk)
        self.assertEqual(syn_new.described_scientific_name, "Oldzeta novum")

        # 3. Draft cleaned up & VersionLog recorded
        self.assertEqual(SpeciesDraftSession.objects.count(), 0)
        self.assertEqual(SpeciesDraftChange.objects.count(), 0)
        log = SpeciesVersionLog.objects.get(pk=body["version_id"])
        self.assertEqual(log.published_by, self.species_admin_a)
        self.assertEqual(log.note, "Publish synthetic v2 taxonomy update")
        self.assertEqual(log.changes_count, 5)
        self.assertEqual(len(log.summary), 5)

        # 4. Previous CSVs archived in the exact folder read by Version History & downloadable
        self.assertTrue(log.valid_species_archive.startswith("reference/archive/valid_species/"))
        self.assertTrue(log.described_names_archive.startswith("reference/archive/described_names/"))
        with default_storage.open(log.valid_species_archive, "rb") as fh:
            self.assertEqual(fh.read(), vs_initial)
        with default_storage.open(log.described_names_archive, "rb") as fh:
            self.assertEqual(fh.read(), dn_initial)

        vs_arch_name = os.path.basename(log.valid_species_archive)
        dn_arch_name = os.path.basename(log.described_names_archive)
        arch_resp = self.client.get(
            reverse("download_taxonomy_archive", kwargs={"ref_type": "valid_species", "filename": vs_arch_name})
        )
        self.assertEqual(arch_resp.status_code, 200)
        self.assertEqual(b"".join(arch_resp.streaming_content), vs_initial)

        data_page = self.client.get(reverse("taxonomy_data"))
        self.assertEqual(data_page.status_code, 200)
        self.assertIn(vs_arch_name, data_page.content.decode())
        self.assertIn(dn_arch_name, data_page.content.decode())

        # 5. Newly exported CSVs have exact headers and rows
        with default_storage.open("reference/valid_species.csv", "rb") as fh:
            vs_rows = list(csv.DictReader(io.StringIO(fh.read().decode("utf-8-sig"))))
        self.assertEqual(list(vs_rows[0].keys()), VALID_SPECIES_COLUMNS)
        self.assertEqual([r["valid_species_id"] for r in vs_rows], ["100", "200", "300"])
        self.assertEqual(vs_rows[0]["scientificName"], "Alpha betaprime")
        self.assertEqual(vs_rows[2]["scientificName"], "Zeta novum")

        with default_storage.open("reference/described_names.csv", "rb") as fh:
            dn_rows = list(csv.DictReader(io.StringIO(fh.read().decode("utf-8-sig"))))
        self.assertEqual(list(dn_rows[0].keys()), DESCRIBED_NAMES_COLUMNS)
        self.assertEqual([r["name_id"] for r in dn_rows], ["500", "600"])
        self.assertEqual(dn_rows[1]["name_valid_species_id"], "300")

        # 6. Exported CSVs round-trip cleanly through migrate_taxonomy_to_db
        call_command("migrate_taxonomy_to_db", stdout=io.StringIO())
        self.assertEqual(
            sorted(Taxon.objects.values_list("valid_species_id", "scientific_name")),
            [("100", "Alpha betaprime"), ("200", "Gamma delta"), ("300", "Zeta novum")],
        )
        self.assertEqual(
            sorted(Synonym.objects.values_list("name_id", "taxon__valid_species_id", "described_scientific_name")),
            [("500", "100", "Oldalpha betaprime"), ("600", "300", "Oldzeta novum")],
        )

    def test_synonym_only_publish_only_writes_described_names_csv(self):
        self._seed_initial_csvs()
        self.post_json("species_draft_stage", {
            "kind": "edit_synonym", "target_id": "500", "fields": {"year": "1905"},
        })
        pub = self.post_json("species_draft_publish", {"note": "Fix synonym year"})
        self.assertEqual(pub.status_code, 200)
        log = SpeciesVersionLog.objects.get(pk=pub.json()["version_id"])
        self.assertEqual(log.valid_species_archive, "")
        self.assertTrue(log.described_names_archive.startswith("reference/archive/described_names/"))
        self.assertFalse(default_storage.exists("reference/archive/valid_species"))


@override_settings(FACTS_IN_BACKGROUND=False)
class SpeciesDraftStreamlinedAndSplitMergeTests(SpeciesDraftTestBase):
    """End-to-end tests for streamlined Add autofill, Split species, and Join / Merge species."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.species_admin_a)

    def _seed_initial_csvs(self):
        vs_initial = (
            "\ufeff" + ",".join(VALID_SPECIES_COLUMNS) + "\n"
            "100,Alpha beta,\"AuthorA, 1901\",Testinae,Testini,,Alpha,beta,,AuthorA,1901,Oldalpha\n"
            "200,Gamma delta,\"AuthorB, 1922\",Testinae,Gammini,,Gamma,delta,,AuthorB,1922,Gamma\n"
        ).encode("utf-8")
        dn_initial = (
            "\ufeff" + ",".join(DESCRIBED_NAMES_COLUMNS) + "\n"
            "500,100,Oldalpha beta,\"AuthorA, 1901\",Oldalpha,beta,,AuthorA,1901\n"
            "501,100,Pseudoalpha beta,\"AuthorC, 1933\",Pseudoalpha,beta,,AuthorC,1933\n"
        ).encode("utf-8")
        for path in ("reference/valid_species.csv", "reference/described_names.csv"):
            if default_storage.exists(path):
                default_storage.delete(path)
        default_storage.save("reference/valid_species.csv", ContentFile(vs_initial))
        default_storage.save("reference/described_names.csv", ContentFile(dn_initial))

    def test_add_species_streamlined_autofills_genus_lineage_and_authority(self):
        # User only types scientific_name, authority, and authority_year for an existing genus "Alpha"
        res = self.post_json("species_draft_stage", {
            "kind": "add_species",
            "fields": {
                "scientific_name": "Alpha nova",
                "authority": "Smith",
                "authority_year": "2026",
            },
        })
        self.assertEqual(res.status_code, 200)
        ch = res.json()["change"]
        after = ch["after"]
        self.assertEqual(ch["target_id"], "201")
        self.assertEqual(after["genus"], "Alpha")
        self.assertEqual(after["species"], "nova")
        self.assertEqual(after["subfamily"], "Testinae")
        self.assertEqual(after["tribe"], "Testini")
        self.assertEqual(after["scientific_name_authority"], "Smith, 2026")

        # Unknown genus without subfamily gives a clear static validation error
        bad = self.post_json("species_draft_stage", {
            "kind": "add_species",
            "fields": {"scientific_name": "Brandnewus sp"},
        })
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.json()["error"], "Subfamily is required.")

    def test_add_synonym_streamlined_autofills_binomial_and_authority(self):
        res = self.post_json("species_draft_stage", {
            "kind": "add_synonym",
            "valid_species_id": "100",
            "fields": {
                "described_scientific_name": "Bostrichus beta",
                "authority": "Linnaeus",
                "year": "1758",
            },
        })
        self.assertEqual(res.status_code, 200)
        after = res.json()["change"]["after"]
        self.assertEqual(after["genus"], "Bostrichus")
        self.assertEqual(after["species"], "beta")
        self.assertEqual(after["described_scientific_name_authority"], "Linnaeus, 1758")

    def test_split_species_stages_promotes_synonym_moves_rois_and_publishes_cleanly(self):
        self._seed_initial_csvs()
        roi_keep = make_beetle(taxon=self.t1, bbox="validated")
        roi_move = make_beetle(taxon=self.t1, bbox="validated")
        SpeciesFeaturedImage.objects.create(valid_species_id="100", image_asset=roi_move.image_asset, beetle=roi_move)

        # Status endpoint exposes ROI stubs for the split picker
        status_resp = self.client.get(reverse("species_draft_status"), {"species_id": "100"}).json()
        self.assertEqual(status_resp["roi_count"], 2)
        self.assertEqual(len(status_resp["rois"]), 2)

        # Same name as source is rejected
        same_name = self.post_json("species_draft_stage", {
            "kind": "split_species",
            "target_id": "100",
            "fields": {"scientific_name": "Alpha beta"},
        })
        self.assertEqual(same_name.status_code, 400)
        self.assertIn("different scientific name", same_name.json()["error"])

        # Stage split promoting synonym 501, moving synonym 501 + roi_move, inheriting taxonomy from 100
        res = self.post_json("species_draft_stage", {
            "kind": "split_species",
            "target_id": "100",
            "promote_synonym_id": "501",
            "move_synonym_ids": ["501"],
            "move_roi_ids": [str(roi_move.pk)],
            "fields": {},
        })
        self.assertEqual(res.status_code, 200)
        body = res.json()
        new_id = body["change"]["target_id"]
        self.assertEqual(new_id, "201")
        after = body["change"]["after"]
        self.assertEqual(after["scientific_name"], "Pseudoalpha beta")
        self.assertEqual(after["subfamily"], "Testinae")
        self.assertEqual(after["tribe"], "Testini")
        self.assertEqual(after["authority"], "AuthorC")
        self.assertEqual(after["authority_year"], "1933")
        self.assertEqual(after["move_synonym_ids"], ["501"])
        self.assertEqual(after["move_roi_ids"], [str(roi_move.pk)])

        # Live DB untouched before publish
        self.assertFalse(Taxon.objects.filter(valid_species_id=new_id).exists())
        roi_move.refresh_from_db()
        self.assertEqual(roi_move.depicts_valid_name_id, "100")

        # Duplicate move of the same synonym in a second split is blocked
        dup_syn = self.post_json("species_draft_stage", {
            "kind": "split_species",
            "target_id": "100",
            "move_synonym_ids": ["501"],
            "fields": {"scientific_name": "Alpha tertia"},
        })
        self.assertEqual(dup_syn.status_code, 400)
        self.assertIn("already staged to move", dup_syn.json()["error"])

        # Review shows both CSV exports will run
        review = body["status"]["review"]
        self.assertTrue(review["will_export_valid_species"])
        self.assertTrue(review["will_export_described_names"])

        # Publish split
        pub = self.post_json("species_draft_publish", {"note": "Split Pseudoalpha beta from Alpha beta"})
        self.assertEqual(pub.status_code, 200)
        self.assertTrue(pub.json()["success"])

        # New taxon created, synonym & ROI moved, stale featured image removed on source
        new_taxon = Taxon.objects.get(valid_species_id=new_id)
        self.assertEqual(new_taxon.scientific_name, "Pseudoalpha beta")
        self.assertEqual(new_taxon.subfamily, "Testinae")
        self.assertEqual(new_taxon.tribe, "Testini")

        self.syn2.refresh_from_db()
        self.assertEqual(self.syn2.taxon_id, new_taxon.pk)
        self.syn1.refresh_from_db()
        self.assertEqual(self.syn1.taxon_id, self.t1.pk)

        roi_keep.refresh_from_db()
        roi_move.refresh_from_db()
        self.assertEqual(roi_keep.taxon_id, self.t1.pk)
        self.assertEqual(roi_keep.depicts_valid_name_id, "100")
        self.assertEqual(roi_move.taxon_id, new_taxon.pk)
        self.assertEqual(roi_move.depicts_valid_name_id, new_id)
        self.assertFalse(SpeciesFeaturedImage.objects.filter(valid_species_id="100", image_asset=roi_move.image_asset).exists())

        # Exported CSVs round-trip cleanly through migrate_taxonomy_to_db
        call_command("migrate_taxonomy_to_db", stdout=io.StringIO())
        self.assertEqual(Taxon.objects.count(), 3)
        self.assertEqual(Synonym.objects.get(name_id="501").taxon.valid_species_id, new_id)

    def test_merge_species_guards_and_full_atomic_publish(self):
        self._seed_initial_csvs()
        roi_src = make_beetle(taxon=self.t1, bbox="validated")
        roi_deleted = make_beetle(taxon=self.t1, bbox="validated", is_deleted=True)
        SpeciesFeaturedImage.objects.create(valid_species_id="100", image_asset=roi_src.image_asset, beetle=roi_src)

        scoped_user = User.objects.create_user("scoped-merge-user", password="pw")
        TaxonAssignment.objects.create(user=scoped_user, rank="species", taxon_value="100")

        src_paper_a = KnowledgeSource.objects.create(source_id="doi:10.1000/a", citation="A (2001). Paper A.", year=2001)
        src_paper_b = KnowledgeSource.objects.create(source_id="doi:10.1000/b", citation="B (2002). Paper B.", year=2002)
        KnowledgeTaxon.objects.create(subject="species:100", name="Alpha beta")
        KnowledgeTaxon.objects.create(subject="species:200", name="Gamma delta")

        # Shared host fact (same predicate + target on both 100 and 200 -> should merge evidence without duplicating fact)
        f_src_dup = KnowledgeFact.objects.create(
            fact_id="f_src_dup", subject="species:100", section="hosts", predicate="has_host",
            target="gbif:1", label="Pinus radiata", works=1, in_release=True,
        )
        KnowledgeEvidence.objects.create(fact=f_src_dup, source=src_paper_a, supports=True)
        f_dst_dup = KnowledgeFact.objects.create(
            fact_id="f_dst_dup", subject="species:200", section="hosts", predicate="has_host",
            target="gbif:1", label="Pinus radiata", works=1, in_release=True,
        )
        KnowledgeEvidence.objects.create(fact=f_dst_dup, source=src_paper_b, supports=True)

        # Unique fact on source (should move directly to species:200)
        f_src_unique = KnowledgeFact.objects.create(
            fact_id="f_src_unique", subject="species:100", section="places", predicate="occurs_in",
            target="country:DE", label="Germany", group="Germany", region="Europe", works=1, in_release=True,
        )
        KnowledgeEvidence.objects.create(fact=f_src_unique, source=src_paper_a, supports=True)

        desc = KnowledgeDescription.objects.create(subject="species:100", citation="A (2001). Paper A.", year=2001, original=True)
        key_row = KnowledgeKey.objects.create(subject="species:100", title="Key A", citation="A (2001). Paper A.", year=2001)
        conflict = KnowledgeConflict.objects.create(conflict_id="c_merge_1", subject="species:100", kind="size_outlier", topic="Size")
        edit_row = KnowledgeEdit.objects.create(
            kind=KnowledgeEdit.Kind.ADD, status=KnowledgeEdit.Status.ACCEPTED,
            fact=f_src_unique, subject="species:100", name="Alpha beta", predicate="occurs_in", user=self.species_admin_a,
        )

        # Guard: cannot merge into itself
        self_merge = self.post_json("species_draft_stage", {
            "kind": "merge_species", "target_id": "100", "merge_into_species_id": "100",
        })
        self.assertEqual(self_merge.status_code, 400)
        self.assertIn("into itself", self_merge.json()["error"])

        # Stage merge 100 -> 200
        res = self.post_json("species_draft_stage", {
            "kind": "merge_species",
            "target_id": "100",
            "merge_into_species_id": "200",
            "add_as_synonym": True,
            "move_facts": True,
        })
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["change"]["kind"], "merge_species")

        # Guard: cannot edit a species staged for merge
        blocked_edit = self.post_json("species_draft_stage", {
            "kind": "edit_species", "target_id": "100", "fields": {"tribe": "Other"},
        })
        self.assertEqual(blocked_edit.status_code, 400)
        self.assertIn("staged for merge", blocked_edit.json()["error"])

        # Guard: cannot chain merge 200 -> something while 100 -> 200 is staged
        t3 = make_taxon(valid_species_id="300", scientific_name="Zeta eta", subfamily="Testinae", genus="Zeta", species="eta")
        chain_merge = self.post_json("species_draft_stage", {
            "kind": "merge_species", "target_id": "200", "merge_into_species_id": t3.valid_species_id,
        })
        self.assertEqual(chain_merge.status_code, 400)
        self.assertIn("target of another staged merge", chain_merge.json()["error"])

        # Publish merge
        pub = self.post_json("species_draft_publish", {"note": "Synonymize Alpha beta under Gamma delta"})
        self.assertEqual(pub.status_code, 200)
        self.assertTrue(pub.json()["success"])

        # 1. Source taxon deleted; dest taxon kept
        self.assertFalse(Taxon.objects.filter(valid_species_id="100").exists())
        self.assertTrue(Taxon.objects.filter(valid_species_id="200").exists())

        # 2. Existing synonyms moved + Alpha beta recorded as synonym of 200
        syns_200 = set(Synonym.objects.filter(taxon=self.t2).values_list("described_scientific_name", flat=True))
        self.assertEqual(syns_200, {"Oldalpha beta", "Pseudoalpha beta", "Alpha beta"})

        # 3. Active ROI reassigned, deleted ROI detached, featured image & scoped assignment migrated
        roi_src.refresh_from_db()
        self.assertEqual(roi_src.taxon_id, self.t2.pk)
        self.assertEqual(roi_src.depicts_valid_name_id, "200")
        roi_deleted.refresh_from_db()
        self.assertIsNone(roi_deleted.taxon_id)
        self.assertTrue(SpeciesFeaturedImage.objects.filter(valid_species_id="200", image_asset=roi_src.image_asset).exists())
        self.assertTrue(TaxonAssignment.objects.filter(user=scoped_user, rank="species", taxon_value="200").exists())
        self.assertFalse(TaxonAssignment.objects.filter(user=scoped_user, rank="species", taxon_value="100").exists())

        # 4. KG facts deduplicated & migrated cleanly (duplicate source fact hidden via in_release=False)
        self.assertFalse(KnowledgeFact.objects.filter(pk="f_src_dup", in_release=True).exists())
        f_dst_dup.refresh_from_db()
        self.assertEqual(f_dst_dup.works, 2)
        self.assertEqual(KnowledgeEvidence.objects.filter(fact=f_dst_dup).count(), 2)

        f_src_unique.refresh_from_db()
        self.assertEqual(f_src_unique.subject, "species:200")
        desc.refresh_from_db()
        self.assertEqual(desc.subject, "species:200")
        key_row.refresh_from_db()
        self.assertEqual(key_row.subject, "species:200")
        conflict.refresh_from_db()
        self.assertEqual(conflict.subject, "species:200")
        edit_row.refresh_from_db()
        self.assertEqual(edit_row.subject, "species:200")
        self.assertFalse(KnowledgeTaxon.objects.filter(subject="species:100").exists())

        # 5. Exported CSVs round-trip cleanly through migrate_taxonomy_to_db
        call_command("migrate_taxonomy_to_db", stdout=io.StringIO())
        self.assertFalse(Taxon.objects.filter(valid_species_id="100").exists())
        self.assertEqual(Synonym.objects.filter(taxon__valid_species_id="200").count(), 3)
