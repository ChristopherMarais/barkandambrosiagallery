"""
The beetle-pathogen page is called "Pathogens" (it was "Interactions"), with its own icon: a beetle on its back, legs
up, X-eyed. Its address stays /interactions/ so old links keep working.
"""
from pathlib import Path

from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import areas

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
ICON = '<i class="fi fi-rr-bug-slash text-xl text-gray-700 w-8 text-center"></i>'


def read(name):
    return (TEMPLATES / name).read_text(encoding="utf-8")


class PathogensNameTests(SimpleTestCase):
    def test_the_address_stays(self):
        self.assertEqual(reverse("interactions_preview"), "/interactions/")

    def test_the_menus_no_longer_link_it_and_the_home_page_says_pathogens(self):
        # Pathogens left the menus (owner, 14 Dec 2026): its only link is on the home page
        base = read("base.html")
        self.assertNotIn("Pathogens", base)
        landing = read("landing.html")
        self.assertIn('data-testid="home-pathogens-link"', landing)
        self.assertNotIn('data-testid="home-pathogens-preview-banner"', landing)
        self.assertNotIn(">Preview</span>", landing)
        self.assertIn(">Pathogens</h2>", landing)
        self.assertNotIn("Ecological Interactions", base)
        self.assertNotIn(">Interactions<", base)

    def test_the_phone_header_and_the_back_links_say_pathogens(self):
        sections = (Path(__file__).resolve().parent / "site_sections.py").read_text(encoding="utf-8")
        self.assertIn('("/interactions/", "Pathogens"),', sections)
        for name in ("interaction_review.html", "upload_interaction_proposals.html", "upload_interactions.html"):
            self.assertIn('label="Pathogens" %}', read("beetles/" + name), name)

    def test_the_access_area_is_named_for_it(self):
        switch = areas.BY_KEY[areas.INTERACTIONS]
        self.assertEqual(switch.label, "Pathogen records")
        self.assertEqual(switch.page, "Pathogens: Records")


class CrossedOutBeetleIconTests(SimpleTestCase):
    def test_the_about_box_uses_it(self):
        self.assertNotIn(ICON, read("base.html"))   # off the menus
        self.assertIn('<i class="fi fi-rr-bug-slash text-xl text-gray-700"></i>', read("beetles/interactions_preview.html"))
        for name in ("base.html", "beetles/interactions_preview.html"):
            self.assertNotIn("fi-rr-diagram-project", read(name))
            self.assertNotIn("icon_dead_beetle", read(name))
