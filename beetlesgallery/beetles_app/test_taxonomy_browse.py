"""
The taxonomy browser is where a taxon is read: its images and facts beside the tree, for a species and for a group, with
an "Edit" link for editors only. And what staging showed with no facts loaded: the Edit side has to say so and still be
the Edit side, a synonym's year is printed once, and the list of updates says how it belongs to Edit. Facts are made up.
"""
from django.contrib.auth import get_user_model
from django.urls import reverse

from beetlesgallery.beetles_app.models import AreaGrant, Synonym
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, small_release
from beetlesgallery.beetles_app.test_taxonomy_tabs import TAB

EDIT_LINK = 'data-testid="edit-taxon"'
NO_FACTS = "No literature facts are loaded yet"


class BrowseCase(KnowledgeCase):
    """No release is loaded unless a test loads one: the site as it is before its first facts."""

    def setUp(self):
        super().setUp()
        self.editor = get_user_model().objects.create_user("editor", password="pw")
        AreaGrant.objects.create(user=self.editor, area="facts")
        self.species = reverse("species_page", args=["T-1"])
        self.genus = reverse("group_page", args=["genus", "Testus"])
        self.browser, self.edit_tab, self.updates = (
            reverse("taxonomy_browser"), reverse("taxonomy_edit"), reverse("fact_changes"),
        )

    def html(self, url, **query):
        response = self.client.get(url, query)
        self.assertEqual(response.status_code, 200, url)
        return response.content.decode()

    def current(self, html):
        return [key for _, now, key in TAB.findall(html) if now]


class EditSideWithoutFactsTests(BrowseCase):
    def test_an_editor_is_on_the_edit_side_and_is_told_why_it_is_empty(self):
        self.client.force_login(self.editor)
        self.assertRedirects(
            self.client.get(self.species, {"edit": 1}),
            f"{self.edit_tab}?species=T-1",
            fetch_redirect_response=False,
        )
        self.assertRedirects(
            self.client.get(self.species),
            f"{self.browser}?species=T-1",
            fetch_redirect_response=False,
        )
        html = self.html(self.genus, edit=1)
        self.assertEqual(self.current(html), ["browse"], self.genus)
        for mark in ("data-kg-edit", 'data-testid="edit-side"', NO_FACTS, f'href="{self.updates}"'):
            self.assertIn(mark, html, self.genus)
        reading = self.html(self.genus)
        self.assertEqual(self.current(reading), ["browse"], self.genus)
        for mark in ("data-kg-edit", 'data-testid="edit-side"', NO_FACTS):
            self.assertNotIn(mark, reading, self.genus)

    def test_the_address_alone_still_gives_it_to_nobody(self):
        self.assertRedirects(
            self.client.get(self.species, {"edit": 1}),
            f"{self.browser}?species=T-1",
            fetch_redirect_response=False,
        )
        html = self.html(self.genus, edit=1)
        for mark in ("data-kg-edit", 'data-testid="edit-side"', NO_FACTS):
            self.assertNotIn(mark, html, self.genus)

    def test_with_facts_the_edit_side_links_to_the_updates_and_says_nothing_of_missing_facts(self):
        self.load(small_release())
        self.client.force_login(self.editor)
        self.assertRedirects(
            self.client.get(self.species, {"edit": 1}),
            f"{self.edit_tab}?species=T-1",
            fetch_redirect_response=False,
        )
        html = self.html(self.genus, edit=1)
        self.assertIn('data-testid="edit-side"', html, self.genus)
        self.assertIn(f'href="{self.updates}"', html.split('data-testid="edit-side"')[1].split("</p>")[0], self.genus)
        self.assertNotIn(NO_FACTS, html, self.genus)


class BrowserPanelTests(BrowseCase):
    def test_read_only_browser_has_no_inline_edit_links_even_for_editors(self):
        self.assertIn("const EDIT_MODE = false;", self.html(self.browser))
        self.assertNotIn(EDIT_LINK, self.html(self.browser))
        self.client.force_login(self.editor)
        html = self.html(self.browser)
        self.assertIn("const EDIT_MODE = false;", html)
        self.assertNotIn(EDIT_LINK, html)
        edit_html = self.html(self.edit_tab)
        self.assertIn("const EDIT_MODE = true;", edit_html)

    def test_group_panel_has_no_inline_edit_link_in_read_only_browser(self):
        for loaded in (False, True):
            if loaded: self.load(small_release())
            for actor in (self.user, self.editor):
                self.client.force_login(actor)
                self.assertNotIn(EDIT_LINK, self.html(self.genus, panel=1))

    def test_the_panels_open_without_facts(self):
        for url in (self.species, self.genus):
            html = self.html(url, panel=1)
            self.assertNotIn("<h2>", html, url)   # no fact heading over nothing

    def test_a_group_opens_from_its_name_and_from_an_address(self):
        html = self.html(self.browser)
        self.assertIn("e.isTrusted && hasPanel(node) && !isPhone()", html)          # its name, on a wide screen
        self.assertIn("if (!isPhone() && hasPanel(target.taxNode)) showGroupDetail(target.taxNode, target);", html)
        self.assertIn("@media (min-width: 900px) { .tree-group-info { display: none; } }", html)   # the "i": phones

    def test_the_empty_panel_shows_overview_without_redundant_intro(self):
        for loaded in (False, True):
            if loaded:
                self.load(small_release())
            html = self.html(self.browser)
            self.assertIn('data-testid="subfamilies-overview"', html)
            self.assertNotIn("Choose a subfamily below", html)
            self.assertNotIn("its images and names appear here", html)
            self.assertNotIn("its images and facts appear here", html)
            self.assertNotIn("Select a species from the tree", html)

    def test_no_images_is_one_line(self):
        html = self.html(self.browser)
        self.assertIn("No images yet.", html)
        self.assertNotIn("No images recorded", html)


class SynonymYearTests(BrowseCase):
    def names(self):
        return {n["name_id"]: n["authority_line"] for n in
                self.client.get("/taxonomy/described-names/", {"species_id": "T-1"}).json()["names"]}

    def test_the_year_is_printed_once(self):
        both = {"taxon": self.one, "described_scientific_name": "Bostrichus unus", "year": "1837"}
        Synonym.objects.create(name_id="N-1", described_scientific_name_authority="Ratzeburg, 1837", authority="Ratzeburg", **both)
        Synonym.objects.create(name_id="N-2", described_scientific_name_authority="(Ratzeburg, 1837)", **both)
        Synonym.objects.create(name_id="N-3", authority="Ratzeburg", **both)
        Synonym.objects.create(name_id="N-4", described_scientific_name_authority="Ratzeburg", taxon=self.one,
                               described_scientific_name="Bostrichus duo")
        self.assertEqual(self.names(), {"N-1": "Ratzeburg, 1837", "N-2": "(Ratzeburg, 1837)", "N-3": "Ratzeburg, 1837",
                                        "N-4": "Ratzeburg"})

    def test_the_browser_prints_that_line_and_adds_no_year_itself(self):
        html = self.html(self.browser)
        self.assertIn("n.authority_line", html)
        self.assertNotIn("n.year", html)


class UpdatesPageTests(BrowseCase):
    def test_it_tells_an_editor_how_it_belongs_to_edit(self):
        self.assertNotIn('data-testid="edit-how"', self.html(self.updates))
        self.client.force_login(self.editor)
        line = self.html(self.updates).split('data-testid="edit-how"')[1].split("</p>")[0]
        self.assertIn("Edit", line)
        self.assertIn(f'href="{self.edit_tab}"', line)
