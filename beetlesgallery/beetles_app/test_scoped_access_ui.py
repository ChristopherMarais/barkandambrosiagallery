"""
End-to-end security and functional tests for Part 2: Superuser Scoped Assignment Management UI
in both Image Browser (/beetles/) and Account -> Access (/tools/access/).
"""
import json
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, RequestFactory
from django.urls import reverse

from beetlesgallery.beetles_app import areas, scoped_access, scoped_access_views
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    AssignmentAuditLog,
    ImageAssignment,
    KnowledgeFact,
    TaxonAssignment,
    UploadBatch,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

User = get_user_model()


class ScopedAssignmentSecurityAndUITests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.alice = User.objects.create_user("ui_alice", email="alice@example.org", password="pw")
        self.bob = User.objects.create_user("ui_bob", email="bob@example.org", password="pw")
        self.inactive = User.objects.create_user(
            "ui_inactive", email="inactive@example.org", password="pw", is_active=False
        )
        self.priv_staff = User.objects.create_user(
            "ui_priv_staff", email="pstaff@example.org", password="pw", is_staff=True
        )
        for key in (areas.BOXES, areas.ANNOTATE, areas.VALIDATE, areas.ACCESS_REQUESTS, areas.FACTS):
            AreaGrant.objects.create(user=self.priv_staff, area=key)

        self.dead_super = User.objects.create_superuser("ui_dead_su", "deadsu@example.org", "pw")
        self.dead_super.is_active = False
        self.dead_super.save(update_fields=["is_active"])

        self.taxon_ips = make_taxon(
            valid_species_id="1733",
            scientific_name="Ips typographus",
            subfamily="Scolytinae",
            tribe="Ipini",
            genus="Ips",
            species="typographus",
        )
        self.taxon_pini = make_taxon(
            valid_species_id="1734",
            scientific_name="Ips pini",
            subfamily="Scolytinae",
            tribe="Ipini",
            genus="Ips",
            species="pini",
        )
        self.taxon_dendro = make_taxon(
            valid_species_id="2200",
            scientific_name="Dendroctonus ponderosae",
            subfamily="Scolytinae",
            tribe="Hylurgini",
            genus="Dendroctonus",
            species="ponderosae",
        )

        self.batch = UploadBatch.objects.create(
            uploaded_by=self.bob,
            original_filename="ips_batch.csv",
            status=UploadBatch.Status.IMPORTED,
        )
        self.img_usa = make_image(
            added_by=self.bob,
            upload_batch=self.batch,
            image_institution="UF",
            is_validated=False,
        )
        self.roi_usa = make_beetle(
            image=self.img_usa,
            taxon=self.taxon_ips,
            bbox="unvalidated",
            collection_country="USA",
        )
        self.img_usa_val = make_image(
            added_by=self.bob,
            upload_batch=self.batch,
            image_institution="UF",
            is_validated=True,
        )
        self.roi_usa_val = make_beetle(
            image=self.img_usa_val,
            taxon=self.taxon_pini,
            bbox="validated",
            collection_country="USA",
        )
        self.img_germany = make_image(
            added_by=self.bob,
            image_institution="BYU",
            is_validated=False,
        )
        self.roi_germany = make_beetle(
            image=self.img_germany,
            taxon=self.taxon_dendro,
            bbox="unvalidated",
            collection_country="Germany",
        )
        self.img_deleted = make_image(
            added_by=self.bob,
            upload_batch=self.batch,
            image_institution="UF",
            is_validated=False,
        )
        self.img_deleted.delete(deleted_by=self.superuser)

        self.fact_ips = KnowledgeFact.objects.create(
            fact_id="ui-ips-host",
            subject="species:1733",
            section=KnowledgeFact.Section.HOSTS,
            predicate="has_host",
            label="Picea abies",
            statement="Host: Picea abies",
        )
        self.fact_dendro = KnowledgeFact.objects.create(
            fact_id="ui-dendro-host",
            subject="species:2200",
            section=KnowledgeFact.Section.HOSTS,
            predicate="has_host",
            label="Pinus contorta",
            statement="Host: Pinus contorta",
        )

    def _post_json(self, url, payload=None):
        return self.client.post(
            url,
            json.dumps(payload or {}),
            content_type="application/json",
            HTTP_ACCEPT="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

    # ------------------------------------------------------------------
    # 1. Strict Superuser Gating & CSRF Enforcement
    # ------------------------------------------------------------------

    def test_every_assignment_endpoint_strictly_requires_active_superuser(self):
        existing_ta = scoped_access.assign_taxon(
            self.superuser, self.alice, TaxonAssignment.Rank.GENUS, "Ips"
        )
        endpoints = [
            ("POST", reverse("scoped_assign_images"), {"user_id": self.alice.id, "mode": "ids", "image_asset_ids": [str(self.img_usa.id)]}),
            ("POST", reverse("scoped_revoke_images"), {"user_id": self.alice.id, "revoke_all": True}),
            ("POST", reverse("scoped_assign_taxon"), {"user_id": self.alice.id, "rank": "genus", "taxon_value": "Dendroctonus"}),
            ("POST", reverse("scoped_revoke_taxon", args=[existing_ta.pk]), {}),
            ("GET", reverse("scoped_taxon_search") + "?rank=genus&q=Ips", None),
            ("GET", reverse("scoped_user_images", args=[self.alice.id]), None),
        ]

        # Anonymous: HTML redirects to login, JSON/AJAX gets 403
        self.client.logout()
        for method, url, payload in endpoints:
            with self.subTest(actor="anonymous", method=method, url=url):
                if method == "POST":
                    html_res = self.client.post(url, payload or {})
                    self.assertRedirectsToLogin(html_res)
                    json_res = self._post_json(url, payload)
                    self.assertEqual(json_res.status_code, 403)
                else:
                    html_res = self.client.get(url)
                    self.assertRedirectsToLogin(html_res)
                    json_res = self.client.get(url, HTTP_ACCEPT="application/json")
                    self.assertEqual(json_res.status_code, 403)

        # Authenticated non-superusers (basic, staff, privileged staff with ANNOTATE+ACCESS_REQUESTS) -> 403
        for label, actor in (
            ("basic", self.alice),
            ("staff", self.staff),
            ("priv_staff", self.priv_staff),
        ):
            self.client.force_login(actor)
            for method, url, payload in endpoints:
                with self.subTest(actor=label, method=method, url=url):
                    if method == "POST":
                        self.assertEqual(self.client.post(url, payload or {}).status_code, 403)
                        self.assertEqual(self._post_json(url, payload).status_code, 403)
                    else:
                        self.assertEqual(self.client.get(url).status_code, 403)
                        self.assertEqual(self.client.get(url, HTTP_ACCEPT="application/json").status_code, 403)

        # Inactive superuser: Django auth middleware treats session as anonymous (login redirect / 403 JSON),
        # and direct decorator invocation with an inactive superuser object also fails closed with 403.
        self.client.force_login(self.dead_super)
        for method, url, payload in endpoints:
            with self.subTest(actor="inactive_superuser_client", method=method, url=url):
                if method == "POST":
                    self.assertRedirectsToLogin(self.client.post(url, payload or {}))
                    self.assertEqual(self._post_json(url, payload).status_code, 403)
                else:
                    self.assertRedirectsToLogin(self.client.get(url))
                    self.assertEqual(self.client.get(url, HTTP_ACCEPT="application/json").status_code, 403)

        rf = RequestFactory()
        for view_fn, method, kwargs in (
            (scoped_access_views.scoped_assign_images, "POST", {}),
            (scoped_access_views.scoped_revoke_images, "POST", {}),
            (scoped_access_views.scoped_assign_taxon, "POST", {}),
            (scoped_access_views.scoped_revoke_taxon, "POST", {"assignment_id": existing_ta.pk}),
            (scoped_access_views.scoped_taxon_search, "GET", {}),
            (scoped_access_views.scoped_user_images, "GET", {"user_id": self.alice.id}),
        ):
            with self.subTest(actor="inactive_superuser_direct", view=view_fn.__name__):
                req = rf.post("/tools/access/assignments/") if method == "POST" else rf.get("/tools/access/assignments/")
                req.user = self.dead_super
                self.assertEqual(view_fn(req, **kwargs).status_code, 403)

        # Verify zero unintended mutations happened
        self.assertEqual(ImageAssignment.objects.count(), 0)
        self.assertTrue(TaxonAssignment.objects.filter(pk=existing_ta.pk).exists())
        self.assertFalse(TaxonAssignment.objects.filter(taxon_value="Dendroctonus").exists())

        # GET on POST-only endpoints returns 405 for superuser
        self.client.force_login(self.superuser)
        for post_url in (
            reverse("scoped_assign_images"),
            reverse("scoped_revoke_images"),
            reverse("scoped_assign_taxon"),
            reverse("scoped_revoke_taxon", args=[existing_ta.pk]),
        ):
            self.assertEqual(self.client.get(post_url).status_code, 405)

    def test_mutating_endpoints_enforce_csrf_protection(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.superuser)
        res = strict.post(
            reverse("scoped_assign_images"),
            json.dumps({"user_id": self.alice.id, "mode": "ids", "image_asset_ids": [str(self.img_usa.id)]}),
            content_type="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res.status_code, 403)
        self.assertEqual(ImageAssignment.objects.count(), 0)

    # ------------------------------------------------------------------
    # 2. Image Browser UI Gating & End-to-End Flows
    # ------------------------------------------------------------------

    def test_image_browser_renders_assignment_ui_strictly_for_superusers(self):
        for label, actor in (
            ("anonymous", None),
            ("basic", self.alice),
            ("priv_staff", self.priv_staff),
        ):
            self.client.logout()
            if actor is not None:
                self.client.force_login(actor)
            for query, extra in (
                ("", {}),
                ("ssr=1", {}),
                ("partial=1", {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}),
            ):
                with self.subTest(actor=label, query=query):
                    res = self.client.get(f"{reverse('beetles_image_browser')}?{query}", **extra)
                    self.assertEqual(res.status_code, 200)
                    html = res.content.decode()
                    self.assertNotIn('data-testid="ib-assign-open"', html)
                    self.assertNotIn('data-testid="ib-assign-dialog"', html)
                    self.assertNotIn("data-assign-checkbox", html)
                    self.assertNotIn("assignable_users", res.context)

        # Superuser sees controls on shell, ssr, and AJAX results fragment
        self.client.force_login(self.superuser)
        shell = self.client.get(reverse("beetles_image_browser"))
        self.assertEqual(shell.status_code, 200)
        shell_html = shell.content.decode()
        self.assertIn('data-testid="ib-assign-open"', shell_html)
        self.assertIn('data-testid="ib-assign-dialog"', shell_html)
        self.assertIn(self.alice.username, shell_html)
        self.assertNotIn(self.inactive.username, shell_html)

        ajax = self.client.get(
            reverse("beetles_image_browser"),
            {"country": "USA"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(ajax.status_code, 200)
        ajax_html = ajax.content.decode()
        self.assertIn('data-testid="ib-assign-open"', ajax_html)
        self.assertIn("data-assign-checkbox", ajax_html)
        self.assertIn(f'data-image-asset-id="{self.img_usa.id}"', ajax_html)
        self.assertIn('data-has-filters="1"', ajax_html)

    def test_image_browser_assign_selected_ids_grants_scoped_edit_access(self):
        self.client.force_login(self.superuser)
        res = self._post_json(
            reverse("scoped_assign_images"),
            {
                "user_id": self.alice.id,
                "mode": "ids",
                "image_asset_ids": [
                    str(self.img_usa.id),
                    str(self.img_usa_val.id),
                    str(self.img_deleted.id),
                    str(self.img_usa.id),
                ],
                "note": "Review Ips USA",
            },
        )
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["assigned"], 2)
        self.assertEqual(body["total_matched"], 2)
        self.assertEqual(body["username"], self.alice.username)

        self.assertTrue(ImageAssignment.objects.filter(user=self.alice, image_asset=self.img_usa).exists())
        self.assertTrue(ImageAssignment.objects.filter(user=self.alice, image_asset=self.img_usa_val).exists())
        self.assertFalse(ImageAssignment.objects.filter(user=self.alice, image_asset=self.img_deleted).exists())

        log = AssignmentAuditLog.objects.order_by("-id").first()
        self.assertIsNotNone(log)
        self.assertEqual(log.action, AssignmentAuditLog.Action.ASSIGN_IMAGES)
        self.assertEqual(log.count, 2)
        self.assertEqual(log.target_user_id, self.alice.id)
        self.assertIn("Review Ips USA", log.summary)

        # Target user immediately gets scoped edit access on unvalidated assigned image, NOT validated or unassigned
        self.client.force_login(self.alice)
        self.assertEqual(self.client.get(reverse("tool_annotate")).status_code, 200)
        patch_ok = self.client.patch(
            f"/api/v1/image-assets/{self.img_usa.id}/",
            json.dumps({"photographer": "Alice Edited"}),
            content_type="application/json",
        )
        self.assertEqual(patch_ok.status_code, 200)
        self.assertEqual(
            self.client.patch(
                f"/api/v1/image-assets/{self.img_usa_val.id}/",
                json.dumps({"photographer": "Blocked Validated"}),
                content_type="application/json",
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.patch(
                f"/api/v1/image-assets/{self.img_germany.id}/",
                json.dumps({"photographer": "Blocked Other"}),
                content_type="application/json",
            ).status_code,
            404,
        )

    def test_image_browser_assign_by_filter_requires_active_filter_and_enforces_cap(self):
        self.client.force_login(self.superuser)

        # Empty or pagination-only filter is strictly refused with 400
        for empty_q in ("", "page=2&per_page=25&sort=species"):
            res_empty = self._post_json(
                reverse("scoped_assign_images"),
                {"user_id": self.alice.id, "mode": "browser_filter", "filter_query": empty_q},
            )
            self.assertEqual(res_empty.status_code, 400)
            self.assertEqual(ImageAssignment.objects.count(), 0)

        # Exceeding bulk cap is strictly refused with 400
        with mock.patch.object(scoped_access_views, "MAX_BULK_ASSIGN_IMAGES", 1):
            res_cap = self._post_json(
                reverse("scoped_assign_images"),
                {"user_id": self.alice.id, "mode": "browser_filter", "filter_query": "country=USA"},
            )
            self.assertEqual(res_cap.status_code, 400)
            self.assertIn("more than 1", res_cap.json()["error"])
            self.assertEqual(ImageAssignment.objects.count(), 0)

        # Active filter assigns ONLY matching live images (USA -> img_usa + img_usa_val, NOT Germany or deleted)
        res_ok = self._post_json(
            reverse("scoped_assign_images"),
            {
                "user_id": self.alice.id,
                "mode": "browser_filter",
                "filter_query": "country=USA",
                "note": "USA filter batch",
            },
        )
        self.assertEqual(res_ok.status_code, 200, res_ok.content)
        body = res_ok.json()
        self.assertEqual(body["assigned"], 2)
        assigned_ids = set(
            ImageAssignment.objects.filter(user=self.alice).values_list("image_asset_id", flat=True)
        )
        self.assertEqual(assigned_ids, {self.img_usa.id, self.img_usa_val.id})

        # Inactive user rejected
        res_inactive = self._post_json(
            reverse("scoped_assign_images"),
            {"user_id": self.inactive.id, "mode": "browser_filter", "filter_query": "country=USA"},
        )
        self.assertEqual(res_inactive.status_code, 400)

    # ------------------------------------------------------------------
    # 3. Account -> Access Image Assignment, Inspect & Revoke Flows
    # ------------------------------------------------------------------

    def test_access_page_renders_scoped_assignments_and_assign_by_batch_ids_criteria(self):
        self.client.force_login(self.superuser)

        # Page renders all scoped assignment sections cleanly
        page = self.client.get(reverse("access_switches"))
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        for testid in (
            "access-assignments-section",
            "access-image-assignments",
            "access-assign-images-form",
            "access-taxon-assignments",
            "access-assign-taxon-form",
            "access-assignment-audit",
            "access-inspect-dialog",
        ):
            self.assertIn(f'data-testid="{testid}"', html)
        self.assertIn("ips_batch.csv", html)

        # Assign by UploadBatch (form POST -> redirects to /tools/access/#assignments)
        res_batch = self.client.post(
            reverse("scoped_assign_images"),
            {
                "user_id": str(self.alice.id),
                "mode": "batch",
                "upload_batch_id": str(self.batch.id),
                "note": "Batch assign",
            },
        )
        self.assertEqual(res_batch.status_code, 302)
        self.assertEqual(res_batch["Location"], f"{reverse('access_switches')}#assignments")
        self.assertEqual(
            set(ImageAssignment.objects.filter(user=self.alice).values_list("image_asset_id", flat=True)),
            {self.img_usa.id, self.img_usa_val.id},
        )

        # Assign by pasted UUID text with mixed valid + invalid entries
        res_ids = self._post_json(
            reverse("scoped_assign_images"),
            {
                "user_id": self.alice.id,
                "mode": "ids",
                "image_asset_ids_text": f"{self.img_germany.id}\nnot-a-uuid, {self.img_deleted.id}, bogus-123",
                "note": "UUID paste",
            },
        )
        self.assertEqual(res_ids.status_code, 200, res_ids.content)
        ids_body = res_ids.json()
        self.assertEqual(ids_body["assigned"], 1)
        self.assertEqual(ids_body["invalid_count"], 2)
        self.assertTrue(ImageAssignment.objects.filter(user=self.alice, image_asset=self.img_germany).exists())

        # Assign by Institution + Taxon criteria (unvalidated_only=True)
        res_crit = self._post_json(
            reverse("scoped_assign_images"),
            {
                "user_id": self.bob.id,
                "mode": "criteria",
                "institution": "UF",
                "taxon_rank": "genus",
                "taxon_value": "Ips",
                "unvalidated_only": True,
                "note": "UF Ips unvalidated",
            },
        )
        self.assertEqual(res_crit.status_code, 200, res_crit.content)
        self.assertEqual(res_crit.json()["assigned"], 1)
        self.assertEqual(
            set(ImageAssignment.objects.filter(user=self.bob).values_list("image_asset_id", flat=True)),
            {self.img_usa.id},
        )

        # Criteria rejects empty filter and unknown taxon
        self.assertEqual(
            self._post_json(reverse("scoped_assign_images"), {"user_id": self.bob.id, "mode": "criteria"}).status_code,
            400,
        )
        self.assertEqual(
            self._post_json(
                reverse("scoped_assign_images"),
                {"user_id": self.bob.id, "mode": "criteria", "taxon_rank": "genus", "taxon_value": "NoSuchGenus"},
            ).status_code,
            400,
        )

    def test_inspect_user_images_and_revoke_single_and_all_immediately_removes_access(self):
        scoped_access.assign_images(
            self.superuser, self.alice, [self.img_usa.id, self.img_usa_val.id], note="Initial set"
        )
        self.client.force_login(self.superuser)

        # Inspect endpoint returns accurate lock states & metadata
        inspect_res = self.client.get(reverse("scoped_user_images", args=[self.alice.id]))
        self.assertEqual(inspect_res.status_code, 200)
        payload = inspect_res.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["total_count"], 2)
        self.assertEqual(payload["editable_count"], 1)
        self.assertEqual(payload["validated_count"], 1)
        by_id = {row["image_asset_id"]: row for row in payload["images"]}
        self.assertFalse(by_id[str(self.img_usa.id)]["is_validated"])
        self.assertEqual(by_id[str(self.img_usa.id)]["species"], "Ips typographus")
        self.assertEqual(by_id[str(self.img_usa.id)]["institution"], "UF")
        self.assertTrue(by_id[str(self.img_usa_val.id)]["is_validated"])

        # Revoke single image (img_usa)
        revoke_one = self._post_json(
            reverse("scoped_revoke_images"),
            {"user_id": self.alice.id, "image_asset_ids": [str(self.img_usa.id)]},
        )
        self.assertEqual(revoke_one.status_code, 200)
        self.assertEqual(revoke_one.json()["revoked"], 1)
        self.assertEqual(revoke_one.json()["remaining_count"], 1)

        # Alice immediately loses edit access on img_usa
        self.client.force_login(self.alice)
        self.assertFalse(scoped_access.can_edit_image(self.alice, self.img_usa))
        self.assertEqual(
            self.client.patch(
                f"/api/v1/image-assets/{self.img_usa.id}/",
                json.dumps({"photographer": "Should Fail"}),
                content_type="application/json",
            ).status_code,
            404,
        )

        # Revoke all remaining images for alice
        self.client.force_login(self.superuser)
        revoke_all = self.client.post(
            reverse("scoped_revoke_images"),
            {"user_id": str(self.alice.id), "revoke_all": "1"},
        )
        self.assertEqual(revoke_all.status_code, 302)
        self.assertEqual(ImageAssignment.objects.filter(user=self.alice).count(), 0)
        self.assertFalse(scoped_access.has_any_scoped_image_access(self.alice))

        self.client.force_login(self.alice)
        self.assertEqual(self.client.get(reverse("tool_annotate")).status_code, 403)

    # ------------------------------------------------------------------
    # 4. Taxonomy Branch Assignment, Search & Revocation Flows
    # ------------------------------------------------------------------

    def test_taxon_search_assign_and_revoke_flows_with_validation_and_audit(self):
        self.client.force_login(self.superuser)

        # Search endpoint returns valid matches for each rank
        for rank, query, expected_val in (
            ("subfamily", "Scol", "Scolytinae"),
            ("tribe", "Ip", "Ipini"),
            ("genus", "Ip", "Ips"),
            ("species", "typographus", "1733"),
        ):
            with self.subTest(rank=rank):
                sres = self.client.get(reverse("scoped_taxon_search"), {"rank": rank, "q": query})
                self.assertEqual(sres.status_code, 200)
                vals = [item["value"] for item in sres.json()["results"]]
                self.assertIn(expected_val, vals)

        # Invalid rank rejected with 400
        self.assertEqual(
            self.client.get(reverse("scoped_taxon_search"), {"rank": "kingdom", "q": "An"}).status_code,
            400,
        )

        # Reject nonexistent taxon and invalid section
        bad_taxon = self._post_json(
            reverse("scoped_assign_taxon"),
            {"user_id": self.alice.id, "rank": "genus", "taxon_value": "NonexistentGenus"},
        )
        self.assertEqual(bad_taxon.status_code, 400)
        bad_sec = self._post_json(
            reverse("scoped_assign_taxon"),
            {"user_id": self.alice.id, "rank": "genus", "taxon_value": "Ips", "sections": ["not_a_section"]},
        )
        self.assertEqual(bad_sec.status_code, 400)
        self.assertEqual(TaxonAssignment.objects.count(), 0)

        # Assign genus Ips with section allowlist ["hosts", "traits"]
        res_assign = self.client.post(
            reverse("scoped_assign_taxon"),
            {
                "user_id": str(self.alice.id),
                "rank": "genus",
                "taxon_value": "Ips",
                "sections": ["hosts", "traits"],
                "note": "Ips curator",
            },
        )
        self.assertEqual(res_assign.status_code, 302)
        ta = TaxonAssignment.objects.get(user=self.alice, rank="genus", taxon_value="Ips")
        self.assertEqual(ta.sections, ["hosts", "traits"])
        self.assertEqual(ta.note, "Ips curator")

        # Alice immediately gains scoped edit access on Ips hosts/traits, NOT Dendroctonus or DNA
        self.assertTrue(scoped_access.can_open_taxonomy_edit(self.alice))
        self.assertTrue(scoped_access.can_edit_fact(self.alice, self.fact_ips))
        self.assertFalse(scoped_access.can_edit_subject_section(self.alice, "species:1733", "dna"))
        self.assertFalse(scoped_access.can_edit_fact(self.alice, self.fact_dendro))

        # Assign species 2200 with all sections (empty sections)
        res_all = self._post_json(
            reverse("scoped_assign_taxon"),
            {"user_id": self.alice.id, "rank": "species", "taxon_value": "2200", "sections": []},
        )
        self.assertEqual(res_all.status_code, 200, res_all.content)
        self.assertEqual(res_all.json()["assignment"]["sections_display"], "All sections")
        self.assertTrue(scoped_access.can_edit_fact(self.alice, self.fact_dendro))
        self.assertTrue(scoped_access.can_edit_subject_section(self.alice, "species:2200", "dna"))

        # Account -> Access page displays both assignments & audit log rows
        access_html = self.client.get(reverse("access_switches")).content.decode()
        self.assertIn("Ips curator", access_html)
        self.assertIn("Dendroctonus ponderosae (2200)", access_html)
        self.assertIn("Host plants, Morphology", access_html)
        self.assertIn("All sections", access_html)
        self.assertIn('data-testid="assignment-audit-row"', access_html)

        # Revoke genus Ips assignment -> alice immediately loses Ips edit access
        revoke_res = self.client.post(reverse("scoped_revoke_taxon", args=[ta.pk]))
        self.assertEqual(revoke_res.status_code, 302)
        self.assertFalse(TaxonAssignment.objects.filter(pk=ta.pk).exists())
        self.assertFalse(scoped_access.can_edit_fact(self.alice, self.fact_ips))

        # Revoking missing assignment returns 404 JSON cleanly
        missing_res = self._post_json(reverse("scoped_revoke_taxon", args=[999999]))
        self.assertEqual(missing_res.status_code, 404)

        # Verify AssignmentAuditLog captured grants and revocation
        audit_actions = list(
            AssignmentAuditLog.objects.order_by("id").values_list("action", flat=True)
        )
        self.assertIn(AssignmentAuditLog.Action.ASSIGN_TAXON, audit_actions)
        self.assertIn(AssignmentAuditLog.Action.REVOKE_TAXON, audit_actions)
