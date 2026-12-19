"""Regression tests ensuring Game pages and Pathogens About avoid cluttered nested 4-sided box borders."""
from html.parser import HTMLParser
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase


class _BoxBorderDepth(HTMLParser):
    _SKIP = frozenset({
        "input", "select", "textarea", "button", "br", "hr", "img", "meta",
        "link", "source", "path", "circle", "rect", "line", "polygon", "use", "option",
    })

    def __init__(self):
        super().__init__()
        self.stack = []
        self.nested = []

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            return
        cls = dict(attrs).get("class", "")
        is_box = "border" in cls.split()
        self.stack.append((tag, is_box, self.getpos()[0]))
        depth = sum(1 for _, b, _ in self.stack if b)
        if is_box and depth >= 2:
            self.nested.append((tag, self.getpos()[0], cls))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break


class BorderSimplificationTests(SimpleTestCase):
    TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates"

    def test_game_history_review_and_settings_avoid_nested_container_boxes(self):
        for rel in (
            "beetles/game_history.html",
            "beetles/game_round_review.html",
            "beetles/game_settings.html",
        ):
            with self.subTest(template=rel):
                parser = _BoxBorderDepth()
                parser.feed((self.TEMPLATES / rel).read_text(encoding="utf-8"))
                self.assertEqual(parser.nested, [], f"Nested box borders found in {rel}: {parser.nested}")

    def test_pathogens_about_tab_avoids_nested_container_boxes(self):
        html = (self.TEMPLATES / "beetles/interactions_preview.html").read_text(encoding="utf-8")
        about = html[html.index('id="tab-pane-about"'):html.index('id="tab-pane-browse"')]
        parser = _BoxBorderDepth()
        parser.feed(about)
        nested_divs = [item for item in parser.nested if item[0] in ("div", "section", "details", "ul", "ol")]
        self.assertEqual(nested_divs, [], f"Nested container borders found in Pathogens About tab: {nested_divs}")

