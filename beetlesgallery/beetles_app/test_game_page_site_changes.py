"""
The game page follows the site's changes (#604, #606, #608): a start with nothing in the chosen game still shows the
game choices, a level-up's badge falls back to level 1's colours, and a badge pop-up sits on a card in its own colours.
"""
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

PAGE = (Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles" / "game_play.html").read_text(encoding="utf-8")


def js_function(name):
    start = PAGE.index(f"function {name}(")
    return PAGE[start:PAGE.index("\n  }\n", start)]


class GamePageSiteChangesTests(SimpleTestCase):
    def test_an_error_keeps_its_json(self):
        self.assertIn("err.data = data;", js_function("api"))

    def test_nothing_to_play_still_shows_the_game_choices(self):
        start = js_function("startFeed")
        self.assertIn("if (e.data && e.data.prefs) renderPrefs(e.data.prefs);", start)
        self.assertLess(start.index("renderPrefs(e.data.prefs)"), start.index("showError(e.message, () => startFeed(fresh))"))

    def test_level_and_badge_popups_share_unified_accent_and_icon_fallbacks(self):
        popups_js = (Path(settings.BASE_DIR) / "beetlesgallery" / "static" / "js" / "game_popups.js").read_text(encoding="utf-8")
        popups_css = (Path(settings.BASE_DIR) / "beetlesgallery" / "static" / "css" / "game_popups.css").read_text(encoding="utf-8")
        self.assertIn("window.GamePopups.show(event", js_function("toast"))
        self.assertIn('level: "fi-rr-egg"', popups_js)
        self.assertIn('badge: "fi-rr-medal"', popups_js)
        self.assertIn('box.style.setProperty("--gp-accent", colour)', popups_js)
        self.assertIn("border-left: 4px solid var(--gp-accent, #9ca3af);", popups_css)
        self.assertIn("background: #4b5563;", popups_css)
