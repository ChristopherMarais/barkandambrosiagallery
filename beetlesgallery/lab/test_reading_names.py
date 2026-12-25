"""Reading the page Names: deciding is a button, Undo is in view, and the search of our list keeps the cursor."""
import re

from django.urls import reverse

from .test_names import ID
from .test_names_page import NamesPageCase, text


class DecideTests(NamesPageCase):
    def test_a_suggestion_is_text_and_a_button_of_its_own(self):
        self.at_lab(1, "Fictus minorr")
        page = self.client.get(reverse("samples_names")).content.decode()
        [button] = re.findall(rf'<button name="taxon" value="{ID}Fictus minor"[^>]*>(.*?)</button>', page, re.S)
        self.assertEqual(text(button), "It is this one")
        self.assertIn("Fictus minor", text(page.partition('data-testid="offers"')[2].partition("<button name=\"taxon\"")[0]))

    def test_the_search_of_the_page_names_asks_for_buttons_and_the_forms_do_not(self):
        url = reverse("samples_species")
        page = self.client.get(url, {"q": "fictus", "decide": "1"}).content.decode()
        self.assertEqual(page.count(">It is this one<"), 2)
        self.assertNotIn("It is this one", self.client.get(url, {"q": "fictus"}).content.decode())
        self.at_lab(1, "Fictus minorr")
        self.assertContains(self.client.get(reverse("samples_names")), "decide=1")

    def test_undo_is_beside_who_and_when_and_not_inside_what_opens(self):
        self.at_lab(1, "Fictus minorr")
        self.say(1, taxon=ID + "Fictus minor")
        page = self.client.get(reverse("samples_names"), {"show": "decided"}).content.decode()
        row = page.partition('data-name="1"')[2].partition("</li>")[0]
        self.assertIn('name="undo"', row.partition("<details")[0])
        self.assertEqual(page.count('name="undo"'), 1)

    def test_the_search_box_gets_the_cursor(self):
        self.at_lab(1, "Fictus minorr")
        page = self.client.get(reverse("samples_names")).content.decode()
        self.assertIn("summary[data-search]", page)
        self.assertIn("data-search", page.partition("Search our list")[0][-400:])
