"""Leaving the game shows a turning spinner while the answers save (owner: it looked frozen), and the loading facts
include that all the art on the site is drawn by hand."""
from pathlib import Path

from django.test import SimpleTestCase

BASE = Path(__file__).resolve().parent.parent
PAGE = (BASE / "templates" / "beetles" / "game_play.html").read_text(encoding="utf-8")
MODAL_HTML = (BASE / "templates" / "beetles" / "includes" / "game_exit_modal.html").read_text(encoding="utf-8")
MODAL_JS = (BASE / "static" / "js" / "game_exit_modal.js").read_text(encoding="utf-8")


class ExitSavingTests(SimpleTestCase):
    def test_the_recap_has_a_spinner_that_shows_while_saving(self):
        self.assertIn('<p id="recap-saving" class="hidden', MODAL_HTML)
        self.assertIn('<span class="loading-spinner loading-spinner-md"', MODAL_HTML)
        self.assertIn('{% include "beetles/includes/game_exit_modal.html" %}', PAGE)
        handler = MODAL_JS[MODAL_JS.index("function open(opts)"):MODAL_JS.index("dlg.addEventListener")]
        self.assertLess(handler.index("setSaving(true);"), handler.index("leaving.then("))
        self.assertGreater(handler.index("setSaving(false);"), handler.index("leaving.then("))

    def test_the_hand_drawn_art_fact(self):
        facts = PAGE[PAGE.index("const LOADING_FACTS = ["):]
        facts = facts[:facts.index("];")]
        self.assertIn('"All the art on this website is drawn by hand, by people."', facts)


class RecapBackLinkTests(SimpleTestCase):
    def test_the_finishing_screen_drops_the_redundant_top_back_link_and_keeps_exit(self):
        recap = MODAL_HTML[:MODAL_HTML.index('id="recap-title"')]
        self.assertNotIn('data-testid="recap-back"', recap)
        self.assertNotIn('beetles/includes/back_link.html', recap)
        self.assertIn('data-testid="recap-home">Exit</a>', MODAL_HTML)
