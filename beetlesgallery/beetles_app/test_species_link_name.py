"""A link to one species in the Taxonomy browser: its name is in the page from the start, not only when the whole tree is there."""
from django.urls import reverse

from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_taxon


class SpeciesLinkTests(PageBehaviourCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        make_taxon("T-IPS", scientific_name="Ips typographus", subfamily="Scolytinae", genus="Ips")

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def asked_name(self, **query):
        response = self.client.get(reverse("taxonomy_browser"), query)
        self.assertEqual(response.status_code, 200)
        [name] = [line.partition('data-asked-species-name="')[2].partition('"')[0]
                  for line in response.content.decode().splitlines() if 'id="taxonomy-browser-root"' in line]
        return name

    def test_the_name_of_the_species_that_was_asked_for(self):
        self.assertEqual(self.asked_name(species="T-IPS"), "Ips typographus")

    def test_none_for_another_page_or_an_unknown_species(self):
        self.assertEqual([self.asked_name(), self.asked_name(genus="Ips"), self.asked_name(species="unknown")], ["", "", ""])

    def test_the_heading_shows_it(self):
        page = self.client.get(reverse("taxonomy_browser")).content.decode()
        self.assertIn("asked_name: browserSection.dataset.askedSpeciesName", page)
        self.assertIn('node.scientific_name || node.asked_name || "Loading…"', page)
