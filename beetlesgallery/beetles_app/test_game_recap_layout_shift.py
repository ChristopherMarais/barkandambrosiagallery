"""Unified Session summary exit modal (#recap) never shifts its action buttons upward when loading completes."""
import re
from pathlib import Path

from django.test import SimpleTestCase

BASE = Path(__file__).resolve().parent.parent
TEMPLATES = BASE / "templates" / "beetles"
STYLE_CSS = BASE / "static" / "css" / "style.css"
MODAL_HTML = (TEMPLATES / "includes" / "game_exit_modal.html").read_text(encoding="utf-8")
MODAL_CSS = (BASE / "static" / "css" / "game_exit_modal.css").read_text(encoding="utf-8")
MODAL_JS = (BASE / "static" / "js" / "game_exit_modal.js").read_text(encoding="utf-8")
RECAP = MODAL_HTML[:MODAL_HTML.index('<dialog id="recap-losses-dialog"')]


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

        # Reserved status band height and spacing live in the shared exit modal stylesheet
        self.assertRegex(
            MODAL_CSS,
            r"#recap-status\s*\{[^}]*display:\s*flex;[^}]*min-height:\s*3rem;",
        )
        self.assertRegex(MODAL_CSS, r"#recap-status\s*>\s*p\s*\{\s*margin:\s*0;\s*\}")
        self.assertRegex(MODAL_CSS, r"#recap-saving\.hidden\s*\{\s*display:\s*none;\s*\}")

    def test_stats_badges_and_learn_button_start_hidden_until_session_has_activity(self):
        stats_match = re.search(r'<div[^>]*id="recap-stats"[^>]*>', RECAP)
        self.assertIsNotNone(stats_match)
        self.assertIn("hidden", stats_match.group(0))

        badges_match = re.search(r'<div[^>]*id="recap-badges"[^>]*>', RECAP)
        self.assertIsNotNone(badges_match)
        self.assertIn("hidden", badges_match.group(0))

        learn_match = re.search(r'<button[^>]*id="recap-learn"[^>]*>', RECAP, re.S)
        self.assertIsNotNone(learn_match)
        self.assertIn("hidden", learn_match.group(0))
        self.assertIn("disabled", learn_match.group(0))

        # Action buttons stay below status, stats, and badges
        self.assertLess(RECAP.index('id="recap-status"'), RECAP.index('id="recap-stats"'))
        self.assertLess(RECAP.index('id="recap-stats"'), RECAP.index('id="recap-badges"'))
        self.assertLess(RECAP.index('id="recap-badges"'), RECAP.index('id="recap-more"'))

    def test_recap_scripts_hide_empty_badges_and_only_show_learn_when_labelled(self):
        self.assertIn('if (statsEl) statsEl.classList.add("hidden");', MODAL_JS)
        self.assertIn('badgesEl.replaceChildren();', MODAL_JS)
        self.assertIn('badgesEl.classList.add("hidden");', MODAL_JS)
        self.assertIn('badgesEl.classList.toggle("hidden", !list.length);', MODAL_JS)
        self.assertIn('if (learnBtn && labelled > 0)', MODAL_JS)
        self.assertIn('learnBtn.classList.add("hidden");', MODAL_JS)
        self.assertIn('learnBtn.classList.remove("hidden");', MODAL_JS)

    def test_recap_uses_only_compiled_tailwind_utilities(self):
        built = STYLE_CSS.read_text(encoding="utf-8")
        for utility in (".hidden", ".inline-flex", ".items-center", ".shrink-0", ".btn-primary", ".btn-secondary"):
            with self.subTest(utility=utility):
                self.assertIn(utility, built)
