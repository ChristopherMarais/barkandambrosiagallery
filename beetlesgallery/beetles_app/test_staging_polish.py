"""Small things found while looking at the staging site on 14 December 2026."""
from pathlib import Path

from django.urls import reverse

from beetlesgallery.beetles_app import knowledge
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_taxon

STATIC = Path(__file__).resolve().parent.parent / "static"


class TaxonPhotoTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.taxon = make_taxon("T-1", scientific_name="Testus unus", genus="Testus", species="unus", tribe="Testini", subfamily="Scolytinae")
        for i in range(2):
            asset = make_beetle(taxon=self.taxon).image_asset
            asset.thumb_small, asset.image_file = f"thumbs/{i}_96.webp", f"originals/{i}.jpg"
            asset.save()
        self.client.force_login(self.user)

    def test_only_the_large_photo_of_a_species_gets_the_whole_image(self):
        photos, n = knowledge.images("T-1")
        self.assertEqual(n, 2)
        self.assertIn("/preview/", photos[0]["full"])
        self.assertNotIn("originals/", photos[0]["full"])
        self.assertEqual(photos[1]["full"], "")
        self.assertRedirects(
            self.client.get(reverse("species_page", args=["T-1"])),
            f"{reverse('taxonomy_browser')}?species=T-1",
            fetch_redirect_response=False,
        )

    def test_the_photos_of_a_group_are_shown_as_daughter_taxa_cards(self):
        for query in ({}, {"panel": 1}):
            resp = self.client.get(reverse("group_page", args=["genus", "Testus"]), query)
            self.assertContains(resp, 'data-taxon-rank="species"')
            self.assertNotContains(resp, "kg-photos-group")
        self.assertIn("progressiveImages(element)", (STATIC / "js" / "taxon_facts.js").read_text(encoding="utf-8"))

    def test_the_number_of_species_is_clean_without_children_link(self):
        page = reverse("group_page", args=["genus", "Testus"])
        for query in ({}, {"panel": 1}):
            resp = self.client.get(page, query)
            self.assertContains(resp, '<th scope="row">Species</th>')
            self.assertNotContains(resp, "#kg-children")

    def test_the_link_to_the_images_has_no_loose_ends(self):
        self.assertRedirects(
            self.client.get(reverse("species_page", args=["T-1"])),
            f"{reverse('taxonomy_browser')}?species=T-1",
            fetch_redirect_response=False,
        )
        self.assertContains(self.client.get(reverse("group_page", args=["genus", "Testus"])), '?genus=Testus"')


class BackLinkTests(PageBehaviourCase):
    def test_pages_with_tabs_do_not_also_point_back(self):
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        for name in ("bulk_validate", "taxonomy_data", "upload_predictions", "access_requests", "site_notice", "fact_changes"):
            with self.subTest(name):
                page = self.client.get(reverse(name))
                self.assertContains(page, 'data-testid="page-tabs"')
                self.assertNotContains(page, "&larr;")

    def test_taxonomy_data_subpages_back_link_policy(self):
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        self.assertRedirects(
            self.client.get(reverse("facts_bulk")),
            reverse("taxonomy_data") + "#bulk-update",
            fetch_redirect_response=False,
        )
        self.assertRedirects(
            self.client.get(reverse("knowledge_load")),
            reverse("taxonomy_data") + "#upload-bulk-facts",
            fetch_redirect_response=False,
        )
        self.assertNotContains(self.client.get(reverse("taxonomy_data")), "&larr;")

    def test_the_list_of_updates_keeps_its_way_back_for_those_without_tabs(self):
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse("fact_changes")), "&larr; Taxonomy browser")


class LoginPageTests(PageBehaviourCase):
    def test_there_is_one_main(self):
        self.assertContains(self.client.get(reverse("login")), "<main", count=1)
