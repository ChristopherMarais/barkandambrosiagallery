"""
The two sides of the taxonomy pages. Reading is what every account does: the facts and their sources, Agree and
Question this, comments; the Browse tab leads to the taxonomy browser, opened at the taxon of the page. Edit, with everything that updates a fact, is only for editors (the "facts" area): they have
the Edit tab in the Taxonomy section's strip (site_sections.py), the address alone gives the Edit side to nobody, and
the forms refuse everybody else. The facts here are made up (test_knowledge.small_release).
"""
import re
from html import unescape

from django.urls import reverse

from beetlesgallery.beetles_app.models import AreaGrant, KnowledgeComment, KnowledgeEdit, KnowledgeOpenGroup, KnowledgeVote
from beetlesgallery.beetles_app.test_knowledge_edits import NEW, EditCase

TAB = re.compile(r'<a href="([^"]*)" class="[^"]*"( aria-current="page")? data-testid="tab-taxonomy-(\w+)">')
# What only the Edit side has: on a page, and in a fact's pop-up
ON_PAGE = ('data-kg-edit', 'class="kg-add"', 'data-testid="add-fact"')
IN_POPUP = ('data-testid="edit-fact"',)
REFUSED = 'data-testid="needs-access"'


class TabsCase(EditCase):
    def setUp(self):
        super().setUp()
        self.species = reverse("species_page", args=["T-1"])
        self.genus = reverse("group_page", args=["genus", "Testus"])
        self.browser, self.edit_tab, self.updates = (
            reverse("taxonomy_browser"), reverse("taxonomy_edit"), reverse("fact_changes"),
        )
        self.popup = reverse("fact_card", args=["f1"])
        # the browser opened at the species, and at the genus
        self.at = {self.species: self.browser + "?species=T-1",
                   self.genus: self.browser + "?subfamily=Scolytinae&tribe=Testini&genus=Testus"}

    def tabs(self, url, **query):
        """({tab: address}, [the current tab]) of the Taxonomy section's strip on a page; ({}, []) without a strip."""
        found = TAB.findall(self.client.get(url, query).content.decode())
        return {key: unescape(href) for href, _, key in found}, [key for _, now, key in found if now]

    def has(self, url, *marks, **query):
        """Which of these marks the page (or pop-up) has."""
        html = self.client.get(url, query).content.decode()
        return [mark for mark in marks if mark in html]


class WhoSeesTheTabsTests(TabsCase):
    def test_an_ordinary_account_reads_and_has_no_strip(self):
        for url in (self.browser, self.genus, self.updates):
            self.assertEqual(self.tabs(url), ({}, []), url)   # one tab left: no strip
            self.assertEqual(self.tabs(url, edit=1), ({}, []), url)
        self.assertRedirects(self.client.get(self.species), self.at[self.species], fetch_redirect_response=False)
        self.assertRedirects(self.client.get(self.species, {"edit": 1}), self.at[self.species], fetch_redirect_response=False)

    def test_another_tab_of_the_section_does_not_bring_edit(self):
        AreaGrant.objects.create(user=self.user, area="bulk_facts")
        for url in (self.browser, self.updates):
            links, current = self.tabs(url, edit=1)
            self.assertEqual((sorted(links), current), (["browse", "data"], ["browse"]), url)
        self.assertRedirects(self.client.get(self.species, {"edit": 1}), self.at[self.species], fetch_redirect_response=False)

    def test_an_editor_has_both_and_edit_tab_always_opens_taxonomy_edit(self):
        self.as_editor()
        self.assertRedirects(self.client.get(self.species), self.at[self.species], fetch_redirect_response=False)
        self.assertRedirects(
            self.client.get(self.species, {"edit": 1}),
            f"{self.edit_tab}?species=T-1",
            fetch_redirect_response=False,
        )
        there = {"browse": self.at[self.genus], "edit": self.edit_tab}
        self.assertEqual(self.tabs(self.genus), (there, ["browse"]))
        self.assertEqual(self.tabs(self.genus, edit=1), (there, ["browse"]))

    def test_for_the_browser_the_edit_side_is_the_dedicated_edit_tab(self):
        self.as_editor()
        there = {"browse": self.browser, "edit": self.edit_tab}
        self.assertEqual(self.tabs(self.browser), (there, ["browse"]))
        self.assertEqual(self.tabs(self.edit_tab), (there, ["edit"]))
        self.assertEqual(self.tabs(self.updates), (there, ["edit"]))

    def test_the_updates_of_one_taxon_lead_back_to_it_in_the_browser(self):
        self.as_editor()
        for taxon, page in (("species:T-1", self.species), ("genus:Testus", self.genus)):
            self.assertEqual(self.tabs(self.updates, taxon=taxon), ({"browse": self.at[page], "edit": self.edit_tab}, ["edit"]))


class ReadingTests(TabsCase):
    def test_it_has_nothing_that_updates_a_fact_for_an_editor_either(self):
        for who in (None, self.as_editor):
            if who: who()
            self.assertEqual(self.has(self.species, *ON_PAGE, 'data-testid="open-group"', panel=1), [])
            self.assertEqual(self.has(self.genus, *ON_PAGE, 'data-testid="open-group"'), [])
            self.assertEqual(self.has(self.popup, *IN_POPUP), [])

    def test_it_keeps_what_everyone_reads_and_says(self):
        html = self.client.get(self.genus).content.decode()
        for kept in ('data-testid="facts-csv"', 'data-testid="changes-link"', "flag it for review"):
            self.assertIn(kept, html)
        sp_panel = self.client.get(self.species, {"panel": 1}).content.decode()
        self.assertIn("Flag this fact for editor review", sp_panel)
        self.assertEqual(self.has(self.popup, 'data-testid="flag-review"', 'data-testid="flag-fact-btn"', "Pinus radiata"),
                         ['data-testid="flag-review"', 'data-testid="flag-fact-btn"', "Pinus radiata"])
        self.assertEqual(self.has(self.popup, 'data-testid="comments"', "✓ Agree"), [])

    def test_an_editors_buttons_on_comments_are_on_the_edit_side(self):
        KnowledgeComment.objects.create(fact_id="f1", user=self.user, text="Seen on pine")
        self.assertNotContains(self.client.get(self.popup), 'data-testid="flag-notes"')
        self.as_editor()
        self.assertContains(self.client.get(self.popup, {"edit": 1}), 'data-testid="flag-notes"')
        self.assertContains(self.client.get(self.popup, {"edit": 1}), "Seen on pine")


class EditTests(TabsCase):
    def test_an_editor_gets_everything_that_updates_a_fact(self):
        self.as_editor()
        self.assertEqual(self.has(self.species, 'class="kg-add"', 'data-testid="add-fact"', panel=1, edit=1),
                         ['class="kg-add"', 'data-testid="add-fact"'])
        self.assertEqual(self.has(self.genus, 'data-kg-edit', 'data-testid="add-fact"', edit=1),
                         ['data-kg-edit', 'data-testid="add-fact"'])
        self.assertNotIn('data-testid="open-group"', self.client.get(self.genus, {"edit": 1}).content.decode())
        self.assertEqual(self.has(self.popup, *IN_POPUP, edit=1), list(IN_POPUP))
        self.assertContains(self.client.get(self.updates), "data-kg-edit")

    def test_the_address_alone_gives_it_to_nobody(self):
        self.assertEqual(self.has(self.species, *ON_PAGE, 'data-testid="open-group"', panel=1, edit=1), [])
        self.assertEqual(self.has(self.genus, *ON_PAGE, 'data-testid="open-group"', edit=1), [])
        self.assertEqual(self.has(self.popup, *IN_POPUP, edit=1), [])
        self.assertNotContains(self.client.get(self.updates), "data-kg-edit")

    def test_an_editor_updates_a_fact_in_a_closed_group_too(self):
        KnowledgeOpenGroup.objects.all().delete()
        self.as_editor()
        self.assertContains(self.send(label="picea abies", note="The paper says spruce"), "Saved.")
        self.assertEqual(KnowledgeEdit.objects.get().status, "accepted")
        self.assertContains(self.add(label="Abies alba"), "Added.")
        self.assertEqual(KnowledgeEdit.objects.filter(status="accepted").count(), 2)


class RefusedTests(TabsCase):
    """An ordinary account in a genus that is open: it reads, votes and comments, and updates nothing."""

    def refused(self, response):
        self.assertContains(response, REFUSED, status_code=403)
        self.assertContains(response, "Facts from publications", status_code=403)
        self.assertContains(response, reverse("request_access"), status_code=403)

    def test_the_forms_refuse_an_account_without_the_access(self):
        before = self.label()
        edit, add = reverse("fact_edit", args=["f1"]), reverse("fact_add")
        for mode in ("", "?edit=1"):
            self.refused(self.client.post(edit + mode, {"kind": "correct", "label": "picea abies", "note": "Spruce"}))
            self.refused(self.client.post(edit + mode, {"kind": "source", **NEW}))
            self.refused(self.client.post(edit + mode, {"kind": "remove", "note": "Not in the paper"}))
            self.refused(self.client.get(add + mode, {"taxon": "species:T-1"}))
            self.refused(self.client.get(add + mode, {"taxon": "species:T-1", "predicate": "has_host"}))
            self.refused(self.client.post(add + mode, {"taxon": "species:T-1", "predicate": "has_host", "label": "Abies alba", **NEW}))
        self.assertFalse(KnowledgeEdit.objects.exists())
        self.assertEqual(self.label(), before)

    def test_somebody_not_signed_in_is_sent_to_the_login_page(self):
        self.client.logout()
        for response in (self.send(label="picea abies", note="Spruce"), self.add(label="Abies alba"),
                         self.client.get(reverse("fact_add"), {"taxon": "species:T-1"})):
            self.assertEqual(response.status_code, 302)
            self.assertIn(reverse("login"), response["Location"])
        self.assertFalse(KnowledgeEdit.objects.exists())

    def test_it_still_votes_and_comments(self):
        self.assertEqual(self.client.post(reverse("fact_vote", args=["f1"]), {"says": "question", "reason": "needs_detail"}).status_code, 200)
        self.assertEqual(self.client.post(reverse("fact_comment", args=["f1"]), {"text": "Seen on pine"}).status_code, 200)
        self.assertEqual(list(KnowledgeVote.objects.values_list("user", "agrees", "reason")), [(self.user.pk, False, "needs_detail")])
        self.assertEqual(list(KnowledgeComment.objects.values_list("user", "text")), [(self.user.pk, "Seen on pine")])

    def test_it_still_reads_the_list_of_updates(self):
        self.as_editor()
        self.send(label="picea abies", note="The paper says spruce")
        self.client.force_login(self.user)
        response = self.client.get(self.updates, {"taxon": "species:T-1"})
        self.assertContains(response, "The paper says spruce")
        self.assertNotContains(response, 'name="do"')
