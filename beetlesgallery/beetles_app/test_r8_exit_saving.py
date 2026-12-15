"""Leaving the game shows a turning spinner while the answers save (owner: it looked frozen), and the loading facts
include that all the art on the site is drawn by hand."""
from pathlib import Path

from django.test import SimpleTestCase

PAGE = (Path(__file__).resolve().parent.parent / "templates" / "beetles" / "game_play.html").read_text(encoding="utf-8")


class ExitSavingTests(SimpleTestCase):
    def test_the_recap_has_a_spinner_that_shows_while_saving(self):
        self.assertIn('<p id="recap-saving" class="hidden', PAGE)
        self.assertIn('<span class="loading-spinner loading-spinner-md"', PAGE)
        handler = PAGE[PAGE.index('$("exit").addEventListener("click"'):]
        handler = handler[:handler.index("});")]
        self.assertLess(handler.index('$("recap-saving").classList.remove("hidden")'), handler.index("await leaving"))
        self.assertGreater(handler.index('$("recap-saving").classList.add("hidden")'), handler.index("await leaving"))

    def test_the_hand_drawn_art_fact(self):
        facts = PAGE[PAGE.index("const LOADING_FACTS = ["):]
        facts = facts[:facts.index("];")]
        self.assertIn('"All the art on this website is drawn by hand, by people."', facts)


class RecapBackLinkTests(SimpleTestCase):
    def test_the_finishing_screen_drops_the_redundant_top_back_link_and_keeps_exit(self):
        recap = PAGE[PAGE.index('<div id="recap"'):PAGE.index('id="recap-title"')]
        self.assertNotIn('data-testid="recap-back"', recap)
        self.assertNotIn('beetles/includes/back_link.html', recap)
        self.assertIn('data-testid="recap-home">Exit</a>', PAGE)
