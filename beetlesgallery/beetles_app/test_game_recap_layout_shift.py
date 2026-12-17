"""Post-session recap (#recap) never shifts its action buttons upward when loading completes."""
import re
from pathlib import Path

from django.test import SimpleTestCase

from beetlesgallery.beetles_app.test_r7_review import js_function

TEMPLATES = Path(__file__).resolve().parent.parent / "templates" / "beetles"
STYLE_CSS = Path(__file__).resolve().parent.parent / "static" / "css" / "style.css"
PAGE = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")
STYLE = PAGE[PAGE.index("<style>"):PAGE.index("</style>")]
RECAP = PAGE[PAGE.index('<div id="recap"'):PAGE.index("<!-- Where I lost points modal")]


class RecapNoUpwardShiftTests(SimpleTestCase):
    def test_status_band_wraps_inline_spinner_and_line_with_reserved_height(self):
        self.assertIn('<div id="recap-status" data-testid="recap-status">', RECAP)
        status_start = RECAP.index('<div id="recap-status"')
        status_end = RECAP.index("</div>", status_start)
        status = RECAP[status_start:status_end]
        self.assertIn('<p id="recap-saving" class="hidden inline-flex items-center shrink-0', status)
        self.assertIn('data-testid="recap-saving"', status)
        self.assertIn('role="status"', status)
        self.assertIn('id="recap-line"', status)
        self.assertLess(status.index('id="recap-saving"'), status.index('id="recap-line"'))

        # Reserved status band height and spacing live in the template stylesheet
        self.assertRegex(
            STYLE,
            r"#recap-status\s*\{[^}]*display:\s*flex;[^}]*min-height:\s*3rem;[^}]*margin:\s*0\.35rem 0 1\.25rem;",
        )
        self.assertIn("#recap-status > p { margin: 0; }", STYLE)
        self.assertIn("#recap-saving.hidden { display: none; }", STYLE)

    def test_stats_and_badges_add_zero_extra_height_when_empty_or_hidden(self):
        stats_match = re.search(r'<div[^>]*id="recap-stats"[^>]*>', RECAP)
        self.assertIsNotNone(stats_match)
        stats_tag = stats_match.group(0)
        self.assertIn("hidden", stats_tag)
        self.assertIn("mb-5", stats_tag)
        self.assertNotIn("my-5", stats_tag)
        self.assertNotIn("sm:my-6", stats_tag)

        badges_match = re.search(r'<div[^>]*id="recap-badges"[^>]*>', RECAP)
        self.assertIsNotNone(badges_match)
        self.assertIn("hidden", badges_match.group(0))

        # Action buttons stay below status, stats, and badges
        self.assertLess(RECAP.index('id="recap-status"'), RECAP.index('id="recap-stats"'))
        self.assertLess(RECAP.index('id="recap-stats"'), RECAP.index('id="recap-badges"'))
        self.assertLess(RECAP.index('id="recap-badges"'), RECAP.index('id="recap-more"'))

    def test_recap_scripts_hide_empty_badges_and_keep_spinner_toggles(self):
        recap_state = js_function(PAGE, "recapState")
        self.assertIn('$("recap-stats").classList.toggle("hidden", !stats);', recap_state)
        self.assertIn('$("recap-badges").innerHTML = "";', recap_state)
        self.assertIn('$("recap-badges").classList.add("hidden");', recap_state)

        fill_recap = js_function(PAGE, "fillRecap")
        self.assertIn('holder.classList.toggle("hidden", !r.badges.length);', fill_recap)

    def test_recap_uses_only_compiled_tailwind_utilities(self):
        built = STYLE_CSS.read_text(encoding="utf-8")
        for utility in (".hidden", ".inline-flex", ".items-center", ".shrink-0", ".mb-5", ".mb-6", ".space-y-2"):
            with self.subTest(utility=utility):
                self.assertIn(utility, built)
