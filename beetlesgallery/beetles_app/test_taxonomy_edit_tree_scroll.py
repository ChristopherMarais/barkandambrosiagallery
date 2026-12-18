"""
Regression tests for Taxonomy Browser Edit mode (/taxonomy/edit/) left species tree scrolling:
  - Complete desktop flex containment (height: 100%; min-height: 0; flex-col + flex-1 min-h-0 cards/panels)
    so opening the Edit-mode Filters panel never clips or traps #taxonomy-tree-root.
  - Edit-mode default desktop height and dynamic ResizeObserver-backed viewport height sync
    (syncTaxonomyContainerHeight) that accounts for #taxonomy-edit-banner, dynamically injected
    #species-draft-bar, staging banner, and site notice without jittering on scroll.
  - Mobile @media (max-width: 899px) keeps height: auto and clears inline container height on phones.
  - Edit-mode tree-data returns every species without truncation.
"""
import re

from django.urls import reverse

from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_taxon


def _css_block(html: str, selector: str) -> str:
    idx = html.index(selector)
    start = html.index("{", idx)
    end = html.index("}", start)
    return html[start:end + 1]


class TaxonomyEditTreeScrollTests(PageBehaviourCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        for i in range(1, 7):
            make_taxon(
                f"SCROLL-{i}",
                scientific_name=f"Scrollus species{i}",
                subfamily="Scolytinae",
                tribe="Scrollini",
                genus="Scrollus",
                species=f"species{i}",
            )

    def _get_html(self, url_name: str, *, as_superuser: bool = False) -> str:
        self.client.force_login(self.superuser if as_superuser else self.user)
        resp = self.client.get(reverse(url_name))
        self.assertEqual(resp.status_code, 200)
        return resp.content.decode("utf-8")

    def test_flex_containment_and_scroll_padding_chain_in_both_modes(self):
        for url_name, as_superuser in (("taxonomy_browser", False), ("taxonomy_edit", True)):
            with self.subTest(url=url_name):
                html = self._get_html(url_name, as_superuser=as_superuser)

                tree_sec_css = _css_block(html, ".taxonomy-tree-section {")
                for decl in ("height: 100%;", "min-height: 0;", "display: flex;", "flex-direction: column;"):
                    self.assertIn(decl, tree_sec_css)

                detail_sec_css = _css_block(html, ".taxonomy-detail-section {")
                for decl in ("height: 100%;", "min-height: 0;", "display: flex;", "flex-direction: column;"):
                    self.assertIn(decl, detail_sec_css)

                scroll_panels_css = _css_block(html, "#taxonomy-tree-root,\n  #species-detail-placeholder,")
                self.assertIn("min-height: 0;", scroll_panels_css)
                self.assertIn("overscroll-behavior: contain;", scroll_panels_css)

                tree_root_css = _css_block(html, "#taxonomy-tree-root {")
                self.assertIn("padding-bottom: 1.5rem;", tree_root_css)

                # Both inner cards (tree + detail) carry flex-1 min-h-0 flex flex-col overflow-hidden
                card_class = "border border-gray-200 rounded-lg bg-white shadow-xs h-full flex-1 min-h-0 flex flex-col overflow-hidden"
                self.assertEqual(html.count(card_class), 2)

                # Scroll containers carry min-h-0 and #taxonomy-tree-root carries pb-6
                tree_root_tag = re.search(r'<div id="taxonomy-tree-root" class="([^"]+)"', html)
                self.assertIsNotNone(tree_root_tag)
                tree_classes = tree_root_tag.group(1).split()
                for cls in ("overflow-y-auto", "flex-1", "min-h-0", "pb-6"):
                    self.assertIn(cls, tree_classes)

                placeholder_tag = re.search(r'<div id="species-detail-placeholder" class="([^"]+)"', html)
                self.assertIsNotNone(placeholder_tag)
                for cls in ("overflow-y-auto", "flex-1", "min-h-0"):
                    self.assertIn(cls, placeholder_tag.group(1).split())

                detail_tag = re.search(r'<div id="species-detail-panel" class="([^"]+)"', html)
                self.assertIsNotNone(detail_tag)
                for cls in ("overflow-y-auto", "flex-1", "min-h-0"):
                    self.assertIn(cls, detail_tag.group(1).split())

    def test_edit_mode_pre_js_height_and_read_only_isolation(self):
        readonly_html = self._get_html("taxonomy_browser", as_superuser=False)
        self.assertNotIn("data-kg-edit", readonly_html)
        self.assertIn("height: calc(100vh - 15.5rem);", readonly_html)
        self.assertIn("min-height: 360px;", readonly_html)

        edit_html = self._get_html("taxonomy_edit", as_superuser=True)
        self.assertIn("#taxonomy-browser-root[data-kg-edit] .taxonomy-browser-container", edit_html)
        self.assertIn("height: calc(100vh - 21.5rem);", edit_html)

    def test_mobile_media_query_keeps_auto_height_and_js_clears_inline_height_on_phones(self):
        for url_name, as_superuser in (("taxonomy_browser", False), ("taxonomy_edit", True)):
            with self.subTest(url=url_name):
                html = self._get_html(url_name, as_superuser=as_superuser)
                media_start = html.index("@media (max-width: 899px)")
                media_section = html[media_start : html.index("#mobile-species-bar { display: none; }", media_start)]
                self.assertIn("height: auto; min-height: 0;", media_section)
                self.assertIn(".taxonomy-detail-section { flex: none; width: 100%; height: auto;", media_section)
                if as_superuser:
                    self.assertIn("#taxonomy-browser-root[data-kg-edit] .taxonomy-browser-container", media_section)

                self.assertIn("function syncTaxonomyContainerHeight()", html)
                self.assertIn('if (isPhone()) {', html)
                self.assertIn('browserContainer.style.height = "";', html)

    def test_dynamic_viewport_height_sync_hooks_and_no_mutation_observer(self):
        edit_html = self._get_html("taxonomy_edit", as_superuser=True)
        self.assertNotIn("MutationObserver", edit_html)
        self.assertIn("function syncTaxonomyContainerHeight()", edit_html)
        self.assertIn("function scheduleContainerHeightSync()", edit_html)
        self.assertIn("function observeDynamicBanners()", edit_html)
        self.assertIn('document.getElementById("taxonomy-edit-banner")', edit_html)
        self.assertIn('document.getElementById("species-draft-bar")', edit_html)
        self.assertIn("new ResizeObserver(", edit_html)
        self.assertIn('window.addEventListener("resize", scheduleContainerHeightSync)', edit_html)
        self.assertIn("Math.max(360, Math.floor(window.innerHeight - top - 24))", edit_html)
        self.assertIn("rect.top + scrollY", edit_html)

    def test_edit_mode_tree_data_returns_all_species_without_truncation(self):
        self.client.force_login(self.superuser)
        ro_data = self.client.get(reverse("taxonomy_tree_data")).json()
        edit_data = self.client.get(reverse("taxonomy_tree_data"), {"edit": "1"}).json()

        def collect_species_ids(nodes):
            found = []
            for node in nodes:
                if node.get("level") == "species":
                    found.append(node["species_id"])
                else:
                    found.extend(collect_species_ids(node.get("children") or []))
            return found

        ro_ids = collect_species_ids(ro_data["tree"])
        edit_ids = collect_species_ids(edit_data["tree"])
        self.assertEqual(edit_ids, ro_ids)
        self.assertEqual(len(edit_ids), 6)
        self.assertIn("SCROLL-6", edit_ids)
