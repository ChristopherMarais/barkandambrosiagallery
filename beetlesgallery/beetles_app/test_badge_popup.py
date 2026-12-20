"""
A badge earned during play pops up with the same unified dismissible lighter-grey banner as a level-up:
its icon, coloured left accent, title, how it was earned, close cross button, click-to-dismiss, and confetti
in its colour (none with reduced motion). Events come from game_rewards.play_events
({"kind": "badge", "title", "text", "icon", "tier", "colour"}).
"""
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

PLAY = (Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles" / "game_play.html").read_text(encoding="utf-8")
POPUPS_JS = (Path(settings.BASE_DIR) / "beetlesgallery" / "static" / "js" / "game_popups.js").read_text(encoding="utf-8")
POPUPS_CSS = (Path(settings.BASE_DIR) / "beetlesgallery" / "static" / "css" / "game_popups.css").read_text(encoding="utf-8")


def js_function(source, name):
    start = source.index(f"function {name}(")
    end = source.index("\n  }\n", start)
    return source[start:end]


class BadgePopupTests(SimpleTestCase):
    def test_a_badge_event_uses_unified_game_popups_with_same_look_as_level_up(self):
        self.assertIn("css/game_popups.css", PLAY)
        self.assertIn("js/game_popups.js", PLAY)
        toast_fn = js_function(PLAY, "toast")
        self.assertIn("window.GamePopups.show(event", toast_fn)
        self.assertIn('box.setAttribute("data-testid", "level-pop")', POPUPS_JS)
        self.assertIn('box.setAttribute("data-testid", "badge-pop")', POPUPS_JS)
        self.assertIn("ev.colour", POPUPS_JS)
        self.assertIn("ev.icon", POPUPS_JS)

    def test_badge_and_level_popups_are_dismissible_by_click_or_cross(self):
        self.assertIn('closeBtn.setAttribute("aria-label", "Dismiss")', POPUPS_JS)
        self.assertIn("fi-rr-cross-small", POPUPS_JS)
        self.assertIn('closeBtn.addEventListener("click"', POPUPS_JS)
        self.assertIn('box.addEventListener("click"', POPUPS_JS)
        self.assertIn("e.stopPropagation()", POPUPS_JS)
        self.assertIn("cursor: pointer;", POPUPS_CSS)
        self.assertIn("pointer-events: auto;", POPUPS_CSS)

    def test_confetti_in_its_colour_but_not_with_reduced_motion(self):
        toast_fn = js_function(PLAY, "toast")
        self.assertIn("celebrateEvent(event);", toast_fn)
        celebrate_fn = js_function(PLAY, "celebrateEvent")
        self.assertIn('if (event.kind === "level" || event.kind === "badge")', celebrate_fn)
        self.assertIn('if (!reduceMotion && window.beetleConfetti) window.beetleConfetti($("confetti"), "level", 1, event.colour);',
                      celebrate_fn)

