"""
PR-C3 site-wide consistency audit tests:
  1. data_management.html: server/JS validated status pill parity (no color/width jump),
     heading hierarchy (h3 smaller than h2.section-heading), .page-intro, standardized #log-modal.
  2. Data hubs & upload modals (images_data.html, taxonomy_data.html, upload_predictions.html,
     knowledge_load.html): .page-intro, back link + empty_state on knowledge_load, modal header
     centering, .select-chevron, rounded-xl upload modals with top-right close button, Escape key,
     and .btn-secondary template/definitions buttons.
  3. Pathogens & interaction review (interactions_preview.html, interaction_review.html):
     grouped digits (1 015), standardized #detail-modal, shared pager.html preserving query params,
     and .select-chevron on filter select.
  4. Account & permissions (accounts/my_account.html, accounts/access.html, accounts/needs_access.html):
     aligned action menu rows, modal rounded-xl + close buttons + Escape key + .select-chevron,
     empty_state for "Nobody matches.", .btn-secondary filter/CTA buttons.
  5. Live staging polish (taxonomy_browser.html, team.html): auto-closing search suggestions when
     selecting a species or group, italic genus/species/subspecies/original genus in Taxonomy details,
     digitGroupsText() tree species counts, and synchronous funder logos (no decoding="async").
"""
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app.interaction_views import PAGE_SIZE
from beetlesgallery.beetles_app.models import InteractionProposal, UpdateBatch, UploadBatch
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_taxon

TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates"


def read_template(rel_path):
    return (TEMPLATES / rel_path).read_text(encoding="utf-8")


class DataManagementConsistencyTests(PageBehaviourCase):
    def test_validated_pills_match_js_green_and_width_without_jump(self):
        UploadBatch.objects.create(
            uploaded_by=self.superuser,
            file="uploads/staging/a.csv",
            original_filename="batch.csv",
            status=UploadBatch.Status.VALIDATED,
        )
        UpdateBatch.objects.create(
            uploaded_by=self.superuser,
            file="updates/staging/u.csv",
            original_filename="update.csv",
            status=UpdateBatch.Status.VALIDATED,
        )
        self.client.force_login(self.superuser)
        html = self.client.get(reverse("data_management")).content.decode()

        upload_cell = re.search(r'id="status-upload-[^"]+".*?</td>', html, re.S)
        update_cell = re.search(r'id="status-update-[^"]+".*?</td>', html, re.S)
        self.assertIsNotNone(upload_cell)
        self.assertIsNotNone(update_cell)
        for cell in (upload_cell.group(0), update_cell.group(0)):
            self.assertIn("bg-green-100", cell)
            self.assertIn("text-green-800", cell)
            self.assertIn("w-28", cell)
            self.assertIn("px-2.5 py-0.5", cell)
            self.assertNotIn("bg-gray-100", cell)

        # JS live-poll renders the exact same width & padding class set
        self.assertIn(
            'class="inline-flex items-center justify-center w-28 rounded-full px-2.5 py-0.5 text-xs font-medium capitalize whitespace-nowrap ${badgeClass}"',
            html,
        )

    def test_heading_hierarchy_intro_and_log_modal_standardization(self):
        self.client.force_login(self.superuser)
        html = self.client.get(reverse("data_management")).content.decode()
        self.assertIn('class="page-intro mb-8 max-w-2xl" data-testid="data-actions-intro"', html)
        for heading in ("My downloads", "My uploads", "My updates"):
            self.assertIn(f'<h3 class="text-base font-semibold mb-3 text-gray-900">{heading}</h3>', html)
            self.assertNotIn(f'<h3 class="text-xl font-semibold mb-3 text-gray-800">{heading}</h3>', html)

        modal_start = html.index('id="log-modal"')
        modal_html = html[modal_start:html.index("<script>", modal_start)]
        self.assertIn('role="dialog"', modal_html)
        self.assertIn('aria-modal="true"', modal_html)
        self.assertIn("bg-gray-900/50 backdrop-blur-xs", modal_html)
        self.assertNotIn("bg-black/50", modal_html)
        self.assertIn('aria-label="Close"', modal_html)
        self.assertIn("fi-rr-cross", modal_html)
        self.assertIn("hit-area", modal_html)
        self.assertIn('class="px-6 py-3 border-t border-gray-200 bg-gray-50 flex justify-end"', modal_html)
        self.assertIn('class="btn-secondary"', modal_html)
        self.assertIn("e.key !== 'Escape'", html[html.index("<script>", modal_start):])


class DataHubsAndUploadModalsConsistencyTests(PageBehaviourCase):
    def test_page_intro_used_across_all_data_hubs(self):
        self.client.force_login(self.superuser)
        for url_name in ("images_data", "taxonomy_data", "upload_predictions", "knowledge_load"):
            with self.subTest(url_name=url_name):
                html = self.client.get(reverse(url_name)).content.decode()
                self.assertIn('class="page-intro', html)

    def test_knowledge_load_back_link_and_empty_state(self):
        self.client.force_login(self.superuser)
        html = self.client.get(reverse("knowledge_load")).content.decode()
        self.assertIn(f'href="{reverse("taxonomy_data")}"', html)
        self.assertIn("&larr; Taxonomy data", html)
        history_start = html.index('data-testid="load-history"')
        history_block = html[history_start:html.index("</section>", history_start)]
        self.assertIn("data-empty-state", history_block)
        self.assertIn("fi-rr-database", history_block)
        self.assertIn("No web loads recorded yet.", history_block)

    def test_taxonomy_data_modal_header_select_chevron_and_upload_modal(self):
        self.client.force_login(self.superuser)
        html = self.client.get(reverse("taxonomy_data")).content.decode()
        self.assertIn('<h2 id="species-tables-heading" class="text-lg font-bold text-gray-900">Species tables</h2>', html)
        self.assertIn('id="taxonomy-selector" class="select-chevron', html)

        upload_modal = html[html.index('id="modal-upload-taxonomy"'):html.index('id="modal-update-history"')]
        self.assertIn("rounded-xl", upload_modal)
        self.assertNotIn("rounded-lg bg-white text-left shadow-xl", upload_modal)
        self.assertIn("closeModal('modal-upload-taxonomy')", upload_modal)
        self.assertIn('aria-label="Close"', upload_modal)
        self.assertIn("fi-rr-cross", upload_modal)
        self.assertIn("hit-area", upload_modal)

    def test_images_data_and_upload_predictions_modals_buttons_and_escape(self):
        self.client.force_login(self.superuser)
        img_html = self.client.get(reverse("images_data")).content.decode()
        for modal_id, next_id, tpl_name in (
            ("modal-upload-new", "modal-update-existing", "beetles_upload_template.csv"),
            ("modal-update-existing", "modal-field-definitions", "beetles_update_template.csv"),
        ):
            start = img_html.index(f'id="{modal_id}"')
            chunk = img_html[start:img_html.index(f'id="{next_id}"')]
            self.assertIn("rounded-xl", chunk, modal_id)
            self.assertIn(f"closeModal('{modal_id}')", chunk, modal_id)
            self.assertIn('aria-label="Close"', chunk, modal_id)
            self.assertIn("fi-rr-cross", chunk, modal_id)
            self.assertIn("hit-area", chunk, modal_id)
            tpl_tag = re.search(rf'<a\s+href="[^"]*{re.escape(tpl_name)}"[^>]*>', chunk)
            self.assertIsNotNone(tpl_tag, modal_id)
            self.assertIn("btn-secondary", tpl_tag.group(0), modal_id)
            self.assertNotIn("border-dashed", tpl_tag.group(0), modal_id)
            def_tag = re.search(r'<button\s+type="button"\s+onclick="openModal\(\'modal-field-definitions\'\)"[^>]*>', chunk)
            self.assertIsNotNone(def_tag, modal_id)
            self.assertIn("btn-secondary", def_tag.group(0), modal_id)
        self.assertIn("e.key !== 'Escape'", img_html)
        self.assertIn("'modal-field-definitions', 'modal-upload-new', 'modal-update-existing'", img_html)

        pred_html = self.client.get(reverse("upload_predictions")).content.decode()
        start = pred_html.index('id="modal-upload-predictions"')
        chunk = pred_html[start:pred_html.index('id="modal-prediction-columns"')]
        self.assertIn("rounded-xl", chunk)
        self.assertIn("closeModal('modal-upload-predictions')", chunk)
        self.assertIn('aria-label="Close"', chunk)
        self.assertIn("fi-rr-cross", chunk)
        self.assertIn("hit-area", chunk)
        tpl_tag = re.search(r'<a\s+href="[^"]*predictions_upload_template\.csv"[^>]*>', chunk)
        self.assertIsNotNone(tpl_tag)
        self.assertIn("btn-secondary", tpl_tag.group(0))
        self.assertNotIn("border-dashed", tpl_tag.group(0))
        col_tag = re.search(r'<button\s+type="button"\s+onclick="openModal\(\'modal-prediction-columns\'\)"[^>]*>', chunk)
        self.assertIsNotNone(col_tag)
        self.assertIn("btn-secondary", col_tag.group(0))


class PathogensAndInteractionReviewConsistencyTests(PageBehaviourCase):
    def test_interactions_preview_digit_grouping_and_detail_modal(self):
        html = self.client.get(reverse("interactions_preview")).content.decode()
        self.assertIn("1 015 records", html)
        self.assertNotIn("1,015 records", html)

        modal_start = html.index('id="detail-modal"')
        modal_html = html[modal_start:html.index("<!-- Load Tabulator", modal_start)]
        self.assertIn("bg-gray-900/50 backdrop-blur-xs", modal_html)
        self.assertNotIn("bg-gray-500/75", modal_html)
        self.assertIn("rounded-xl", modal_html)
        self.assertIn('id="close-modal-btn" type="button" aria-label="Close" class="text-gray-400 hover:text-gray-600 transition hit-area"', modal_html)
        self.assertIn('id="close-modal-bottom-btn" type="button" class="btn-secondary"', modal_html)
        self.assertIn('e.key === "Escape"', html)

    def test_interaction_review_uses_shared_pager_preserving_filters_and_select_chevron(self):
        taxon = make_taxon(valid_species_id="1733", genus="Ips", species="typographus", scientific_name="Ips typographus")
        for n in range(PAGE_SIZE + 2):
            InteractionProposal.objects.create(
                beetle_name=taxon.scientific_name,
                beetle_valid_species_id=taxon.valid_species_id,
                taxon=taxon,
                partner_name=f"Fungus {n:03d}",
                category="Fungi",
                relationship="associate",
                source_key=f"10.1/{n}",
                source_doi=f"10.1/{n}",
                status=InteractionProposal.Status.REJECTED,
                score=0.8,
                collector="test",
            )
        self.client.force_login(self.staff)
        html = self.client.get(reverse("interaction_review"), {"status": "rejected", "category": "Fungi"}).content.decode()
        self.assertIn('id="f-category" name="category" class="select-chevron', html)
        self.assertIn('data-testid="pager-claims"', html)
        self.assertIn("status=rejected", html)
        self.assertIn("category=Fungi", html)
        self.assertIn("page=2#claims", html)
        self.assertIn("Page 1 of 2", html)


class AccountAndPermissionsConsistencyTests(PageBehaviourCase):
    def test_my_account_menu_rows_modals_escape_and_select_chevron(self):
        self.client.force_login(self.superuser)
        html = self.client.get(reverse("my_account")).content.decode()
        settings_start = html.index('data-testid="account-settings"')
        settings_block = html[settings_start:html.index('data-testid="active-session-card"')]
        self.assertIn("divide-y divide-gray-200 rounded-lg border border-gray-200 bg-white overflow-hidden", html[settings_start - 120:settings_start + 50])
        self.assertIn("h-10 w-10 shrink-0 items-center justify-center rounded-full bg-gray-100 text-gray-600", settings_block)
        self.assertIn("fi-rr-angle-small-right", settings_block)
        self.assertNotIn("fi-rr-angle-right", settings_block)

        for modal_id in ("modal-password", "modal-create-user", "modal-edit-user"):
            start = html.index(f'id="{modal_id}"')
            chunk = html[start:start + 1500]
            self.assertIn("rounded-xl", chunk, modal_id)
            self.assertIn(f"closeModal('{modal_id}')", chunk, modal_id)
            self.assertIn('aria-label="Close"', chunk, modal_id)
            self.assertIn("fi-rr-cross", chunk, modal_id)
            self.assertIn("hit-area", chunk, modal_id)

        self.assertIn("e.key !== 'Escape'", html)
        self.assertIn("'modal-password', 'modal-create-user', 'modal-edit-user'", html)
        self.assertIn('id="edit-role" class="select-chevron', html)
        self.assertIn('class="select-chevron mt-1 block w-full h-11', html)

    def test_access_page_empty_state_select_chevron_and_secondary_filter_button(self):
        self.client.force_login(self.superuser)
        html = self.client.get(reverse("access_switches"), {"person": "no-such-person-xyz"}).content.decode()
        self.assertIn("data-empty-state", html)
        self.assertIn("Nobody matches.", html)
        self.assertIn('data-testid="switch-level"\n                  class="select-chevron', html.replace("\r\n", "\n"))
        self.assertIn('name="only" class="select-chevron', html)
        self.assertIn('<button type="submit" class="btn-secondary">Filter</button>', html)
        self.assertNotIn('<button type="submit" class="btn-main">Filter</button>', html)

    def test_needs_access_uses_btn_secondary(self):
        src = read_template("accounts/needs_access.html")
        self.assertIn('class="btn-secondary mt-5"', src)
        self.assertNotIn("border-gray-900", src)


class LiveStagingPolishTests(SimpleTestCase):
    def test_taxonomy_browser_closes_suggestions_italicizes_ranks_and_groups_species_counts(self):
        src = read_template("beetles/taxonomy_browser.html")
        self.assertIn("function closeSuggestions()", src)
        sp_fn = src[src.index("function showSpeciesDetail(node)"):src.index("function isPhone()")]
        self.assertIn("closeSuggestions();", sp_fn)
        grp_fn = src[src.index("function showGroupDetail(node, li)"):src.index("function groupInfoButton(node)")]
        self.assertIn("closeSuggestions();", grp_fn)

        for rank in ('"Genus"', '"Species"', '"Subspecies"', '"Original genus"'):
            self.assertRegex(sp_fn, rf'fieldRow\({rank},\s+ref\.\w+,\s+true\)')
        for upright in ('"Subfamily"', '"Tribe"', '"Subtribe"', '"Authority"'):
            self.assertRegex(sp_fn, rf'fieldRow\({upright},\s+ref\.\w+\)')

        self.assertIn("digitGroupsText(node.speciesCount) + ' species)", src)

    def test_team_funder_logos_paint_synchronously_without_decoding_async(self):
        src = read_template("team.html")
        funders = src[src.index('id="funders-heading"'):src.index('id="questions-heading"')]
        self.assertEqual(funders.count("<img "), 4)
        self.assertNotIn('decoding="async"', funders)
