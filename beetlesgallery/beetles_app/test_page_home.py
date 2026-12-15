"""The home page has one button per section: Images, Taxonomy, AI and the game (site_sections.py)."""
import re

from django.urls import reverse

from beetlesgallery.beetles_app.test_pages import PageTestCase

CARD = re.compile(r'<a href="([^"]+)" class="group relative flex items-center gap-3 p-4')

EXPECTED = [
    reverse("beetles_image_browser"),
    reverse("taxonomy_browser"),
    reverse("tool_classify"),
    reverse("game_home"),
    reverse("interactions_preview"),
]


class HomePageCardTests(PageTestCase):
    def cards(self):
        return CARD.findall(self.client.get(reverse("image_browser")).content.decode())

    def test_only_the_four_section_cards_for_visitors(self):
        self.assertEqual(self.cards(), EXPECTED)

    def test_staff_get_the_same_four_cards(self):
        # Annotation and data management are tabs of their sections now; they are not home page cards.
        self.client.force_login(self.staff)
        self.assertEqual(self.cards(), EXPECTED)

    def test_other_pages_stay_reachable(self):
        # From the home page: the sections, and Pathogens (its only link). Annotation is a tab under Images and
        # Data management one under Account.
        self.client.force_login(self.staff)
        page = self.client.get(reverse("image_browser")).content.decode()
        for name in ("taxonomy_browser", "interactions_preview", "my_account"):
            with self.subTest(page=name):
                self.assertIn(reverse(name), page)
        self.assertIn(f'href="{reverse("tool_annotate")}"', self.client.get(reverse("beetles_image_browser")).content.decode())
        self.assertIn(f'href="{reverse("data_management")}"', self.client.get(reverse("my_account")).content.decode())
