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
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import areas
from beetlesgallery.beetles_app.context_processors import (
    SPECIES_REF_LATEST_CACHE_KEY,
    get_latest_taxon_updated_at,
)
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    KnowledgeFact,
    KnowledgeTaxon,
    SpeciesDraftChange,
    SpeciesDraftSession,
    SpeciesVersionLog,
    Synonym,
    Taxon,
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
