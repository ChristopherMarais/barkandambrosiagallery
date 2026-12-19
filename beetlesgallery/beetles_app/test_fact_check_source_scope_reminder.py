"""
Tests for the Fact Check source-scope reminder:
1. Both MCQ and Verify question cards render data-testid="fg-source-scope-note" directly beneath the
   source link (data-testid="fg-open") inside .fg-source.
2. Memory check (is_recall) cards do NOT render fg-source-scope-note (they have no source link).
3. The Fact Check info dialog (fact_game.html) and /game/how/ (includes/fact_game_how.html) both
   reinforce that players check whether the source states the fact, not whether its findings are true.
4. Zero prose dashes (em-dash, en-dash, spaced hyphen) in the added copy and touched templates.
"""
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path
import re

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import fact_game
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer
from beetlesgallery.beetles_app.models import GamePreference
from beetlesgallery.beetles_app.test_fact_game import SCHEDL, ReadingCase
from beetlesgallery.beetles_app.test_fact_game_pages import REAL, draws

BASE = Path(settings.BASE_DIR) / "beetlesgallery"
TEMPLATES = BASE / "templates" / "beetles"
STATIC_CSS = BASE / "static" / "css"

CARD_REMINDER_TEXT = "Check whether the source states this fact, not whether the source's findings are true."
RULES_REMINDER_TEXT = "You are checking whether the source states the fact, not whether the source's findings are true."

_PROSE_DASH_RE = re.compile(r"\u2014|\u2013|&mdash;|&ndash;| - ")
_COMMENT_RE = re.compile(r"\{#.*?#\}|\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}|/\*.*?\*/|<!--.*?-->", re.DOTALL)


class _SourceBoxParser(HTMLParser):
    """Collect direct/nested elements and text inside `.fg-source` containers."""

    def __init__(self):
        super().__init__()
        self._stack = []
        self._source_depth = 0
        self.source_children = []
        self._capture_note = False
        self.note_chunks = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        classes = set((attr_map.get("class") or "").split())
        entered_source = "fg-source" in classes
        if entered_source:
            self._source_depth += 1
        elif self._source_depth > 0:
            self.source_children.append((tag, attr_map))
            if attr_map.get("data-testid") == "fg-source-scope-note":
                self._capture_note = True
        self._stack.append((tag, entered_source, attr_map.get("data-testid")))

    def handle_endtag(self, tag):
        while self._stack:
            open_tag, entered_source, testid = self._stack.pop()
            if testid == "fg-source-scope-note":
                self._capture_note = False
            if entered_source:
                self._source_depth = max(0, self._source_depth - 1)
            if open_tag == tag:
                break

    def handle_data(self, data):
        if self._capture_note:
            self.note_chunks.append(data)

    @property
    def note_text(self):
        return " ".join("".join(self.note_chunks).split())


def _parse_source_box(html):
    parser = _SourceBoxParser()
    parser.feed(html)
    parser.close()
    return parser


class FactCheckSourceScopeReminderTests(ReadingCase):
    def setUp(self):
        super().setUp()
        GamePreference.objects.update_or_create(player=self.anna, defaults={"kept_perks": ["fact_check"]})
        self.client.force_login(self.anna)

    def _assert_scope_note_after_open_link(self, card_html):
        parsed = _parse_source_box(card_html)
        testids = [attrs.get("data-testid") for _tag, attrs in parsed.source_children if attrs.get("data-testid")]
        self.assertIn("fg-open", testids)
        self.assertIn("fg-source-scope-note", testids)
        self.assertGreater(testids.index("fg-source-scope-note"), testids.index("fg-open"))

        note_tag, note_attrs = next(
            (tag, attrs)
            for tag, attrs in parsed.source_children
            if attrs.get("data-testid") == "fg-source-scope-note"
        )
        self.assertEqual(note_tag, "p")
        self.assertIn("fg-hint", (note_attrs.get("class") or "").split())
        self.assertEqual(parsed.note_text, CARD_REMINDER_TEXT)

    def test_mcq_and_verify_cards_show_scope_reminder_inside_fg_source_and_recall_does_not(self):
        # 1. MCQ card shows fg-source-scope-note right beneath fg-open inside .fg-source
        with draws(REAL):
            mcq_resp = self.client.post(reverse("fact_game_next"))
        self.assertEqual(mcq_resp.status_code, 200)
        mcq_card = mcq_resp.json()["card"]
        self.assertIn('data-fg-style="mcq"', mcq_card)
        self._assert_scope_note_after_open_link(mcq_card)

        # 2. Verify (yes/no) fallback card also shows fg-source-scope-note right beneath fg-open inside .fg-source
        FactGameAnswer.objects.all().delete()
        verify_row = self.hand(self.anna, fact_id="h2", source=SCHEDL)
        verify_row.shown = {**verify_row.shown, "style": "verify"}
        verify_row.save(update_fields=["shown"])
        self.assertEqual(fact_game.question(verify_row)["style"], "verify")
        verify_resp = self.client.post(reverse("fact_game_next"))
        self.assertEqual(verify_resp.status_code, 200)
        verify_card = verify_resp.json()["card"]
        self.assertIn('data-fg-style="verify"', verify_card)
        self._assert_scope_note_after_open_link(verify_card)

        # 3. Memory check (is_recall) has no source link and must NOT show fg-source-scope-note
        FactGameAnswer.objects.all().delete()
        self.settle()
        orig = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        FactGameAnswer.objects.filter(pk=orig.pk).update(answered_at=timezone.now() - timedelta(days=5))
        recall_row = fact_game.next_question(self.anna, mode="recall")
        self.assertIsNotNone(recall_row)
        self.assertFalse(recall_row.source_shown)
        recall_resp = self.client.post(reverse("fact_game_next"))
        self.assertEqual(recall_resp.status_code, 200)
        recall_card = recall_resp.json()["card"]
        self.assertIn('data-testid="fg-recall"', recall_card)
        self.assertNotIn('data-testid="fg-open"', recall_card)
        self.assertNotIn('data-testid="fg-source-scope-note"', recall_card)
        self.assertNotIn(CARD_REMINDER_TEXT, recall_card)

    def test_fact_game_info_dialog_and_game_how_include_source_scope_clarification(self):
        # Fact Check page info modal (#fg-info-dialog)
        fact_page = self.client.get(reverse("fact_game"))
        self.assertEqual(fact_page.status_code, 200)
        fact_html = fact_page.content.decode("utf-8")
        info_start = fact_html.index('id="fg-info-dialog"')
        info_end = fact_html.index("</dialog>", info_start)
        info_dialog_html = fact_html[info_start:info_end]
        self.assertIn(RULES_REMINDER_TEXT, info_dialog_html)
        self.assertNotIn("whether the paper", info_dialog_html)

        # /game/how/ Fact Check section (#source / data-testid="how-source")
        how_page = self.client.get(reverse("game_how"))
        self.assertEqual(how_page.status_code, 200)
        how_html = how_page.content.decode("utf-8")
        source_start = how_html.index('data-testid="how-source"')
        source_end = how_html.index("</section>", source_start)
        how_source_html = how_html[source_start:source_end]
        self.assertIn(RULES_REMINDER_TEXT, how_source_html)
        self.assertNotIn("whether the paper", how_source_html)


class SourceScopeCopyAndStyleGuardsTests(SimpleTestCase):
    def test_zero_prose_dashes_in_added_copy_and_touched_templates(self):
        for copy in (CARD_REMINDER_TEXT, RULES_REMINDER_TEXT):
            self.assertIsNone(_PROSE_DASH_RE.search(copy), f"Found prohibited dash in copy: {copy}")

        for rel in (
            "fact_game.html",
            "includes/fact_game_question.html",
            "includes/fact_game_how.html",
        ):
            cleaned = _COMMENT_RE.sub("", (TEMPLATES / rel).read_text(encoding="utf-8"))
            with self.subTest(template=rel):
                self.assertIsNone(_PROSE_DASH_RE.search(cleaned), f"Found prohibited dash in {rel}")

    def test_fg_hint_css_provides_clean_spacing_neutral_text_and_wrap_guard(self):
        fg_css = (STATIC_CSS / "fact_game.css").read_text(encoding="utf-8")
        match = re.search(r"\.fg-hint\s*\{([^}]*)\}", fg_css)
        self.assertIsNotNone(match)
        rule = match.group(1)
        self.assertIn("margin: 0.5rem 0 0;", rule)
        self.assertIn("color: #6b7280;", rule)
        self.assertIn("overflow-wrap: anywhere;", rule)
