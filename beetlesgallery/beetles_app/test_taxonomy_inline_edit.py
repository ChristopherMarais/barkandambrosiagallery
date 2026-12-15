"""
Tests for single-page in-place editing inside the Taxonomy browser:
editors can toggle Edit mode right on /taxonomy/, edit species/group facts and open/close group
voting without leaving the taxonomy tree, while ordinary accounts never receive editing controls.
"""
from pathlib import Path

from django.contrib.auth import get_user_model
from django.urls import reverse

from beetlesgallery.beetles_app.models import AreaGrant, KnowledgeOpenGroup
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, small_release

STATIC = Path(__file__).resolve().parents[2] / "beetlesgallery" / "static"


class TaxonomyInlineEditTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        self.editor = get_user_model().objects.create_user("tax_editor", password="pw")
        AreaGrant.objects.create(user=self.editor, area="facts")
        self.browser = reverse("taxonomy_browser")
        self.species = reverse("species_page", args=["T-1"])
        self.genus = reverse("group_page", args=["genus", "Testus"])

    def test_only_editors_get_inline_edit_toggle_and_mode_on_browser(self):
        section_edit = '<section id="taxonomy-browser-root" class="relative z-0" data-kg-edit>'
        self.client.force_login(self.user)
        html = self.client.get(self.browser, {"edit": "1"}).content.decode()
        self.assertNotIn('data-testid="taxonomy-edit-toggle"', html)
        self.assertNotIn(section_edit, html)

        self.client.force_login(self.editor)
        read_html = self.client.get(self.browser).content.decode()
        self.assertIn('data-testid="taxonomy-edit-toggle"', read_html)
        self.assertNotIn(section_edit, read_html)

        edit_html = self.client.get(self.browser, {"edit": "1"}).content.decode()
        self.assertIn(section_edit, edit_html)
        self.assertIn('aria-pressed="true"', edit_html)

    def test_panel_endpoints_return_edit_controls_only_for_editors(self):
        self.client.force_login(self.user)
        for url in (self.species, self.genus):
            html = self.client.get(url, {"panel": "1", "edit": "1"}).content.decode()
            self.assertNotIn('data-testid="add-fact"', html)
            self.assertNotIn('data-testid="open-group"', html)

        self.client.force_login(self.editor)
        sp_html = self.client.get(self.species, {"panel": "1", "edit": "1"}).content.decode()
        self.assertIn('data-testid="add-fact"', sp_html)
        self.assertIn('class="kg-add"', sp_html)

        gp_html = self.client.get(self.genus, {"panel": "1", "edit": "1"}).content.decode()
        self.assertIn('data-testid="open-group"', gp_html)
        self.assertIn("data-kg-group-open", gp_html)
        self.assertIn('data-testid="add-fact"', gp_html)

    def test_group_open_supports_inline_panel_post_without_redirect(self):
        self.client.force_login(self.editor)
        url = reverse("group_open", args=["genus", "Testus"])
        KnowledgeOpenGroup.objects.filter(subject="genus:Testus").delete()

        res = self.client.post(url, {"open": "1", "panel": "1"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"ok": True})
        self.assertTrue(KnowledgeOpenGroup.objects.filter(subject="genus:Testus").exists())

        res_close = self.client.post(url, {"open": "", "panel": "1"})
        self.assertEqual(res_close.status_code, 200)
        self.assertFalse(KnowledgeOpenGroup.objects.filter(subject="genus:Testus").exists())

    def test_taxon_facts_script_passes_edit_mode_for_panels_and_handles_group_open(self):
        js = (STATIC / "js" / "taxon_facts.js").read_text(encoding="utf-8")
        self.assertIn('fetch(inMode(url + "?panel=1"))', js)
        self.assertIn("form[data-kg-group-open]", js)

