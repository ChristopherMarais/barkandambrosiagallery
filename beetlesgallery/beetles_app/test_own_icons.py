"""Icons and charts come from our own server (owner): a small font with only the icons that the site uses
(scripts/make_icons.py) and a copy of Chart.js. No page loads anything from another company's server."""
import importlib.util
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app.testing import PageBehaviourCase

SITE = Path(settings.BASE_DIR) / "beetlesgallery"
ICONS_CSS = SITE / "static" / "css" / "icons.css"
FONT = SITE / "static" / "fonts" / "uicons" / "uicons-regular-rounded.woff2"

_spec = importlib.util.spec_from_file_location("make_icons", Path(settings.BASE_DIR) / "scripts" / "make_icons.py")
make_icons = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(make_icons)

# What may come from elsewhere, and why
EXCEPTIONS = {
    "https://www.googletagmanager.com/gtag/js?id=": "analytics.js: Google Analytics, only after the visitor agrees",
}

OTHER_SERVER = r"""(?:https?:)?//[^\s"'()<>]+"""
# <script src>, <img src>, <iframe src>, <source srcset>, <video poster>, <object data> ...
IN_A_TAG = re.compile(
    rf"""<(?:script|img|iframe|frame|source|video|audio|embed|object|input|track|image|use)\b[^>]*?"""
    rf"""\s(?:src|srcset|poster|data|href|xlink:href)\s*=\s*["']?\s*({OTHER_SERVER})""", re.I)
# <link href>, unless it only names an address (canonical and the like)
LINK_TAG = re.compile(r"<link\b[^>]*>", re.I)
LINK_LOADS = re.compile(r"""rel\s*=\s*["']?[^"'>]*(stylesheet|preload|prefetch|preconnect|icon|manifest)""", re.I)
IN_A_STYLE = re.compile(rf"""(?:url\(\s*|@import\s+)["']?({OTHER_SERVER})""", re.I)
IN_A_SCRIPT = re.compile(rf"""(?:\.src\s*=|\bimport\(|\bfetch\(|importScripts\()\s*["'`]({OTHER_SERVER})""")


def loaded_from_elsewhere(text):
    found = IN_A_TAG.findall(text) + IN_A_STYLE.findall(text) + IN_A_SCRIPT.findall(text)
    for tag in LINK_TAG.findall(text):
        if LINK_LOADS.search(tag):
            found += re.findall(rf"""href\s*=\s*["']?\s*({OTHER_SERVER})""", tag)
    return [address for address in found if address not in EXCEPTIONS]


def rules():
    return set(re.findall(r"^\.(fi-rr-[a-z0-9-]+):before", ICONS_CSS.read_text(encoding="utf-8"), re.M))


class OwnIconFontTests(SimpleTestCase):
    def test_every_icon_the_site_uses_is_in_our_font(self):
        missing = sorted(make_icons.used_names() - rules())
        self.assertEqual(missing, [], "New icons: run scripts/make_icons.py (see its top).")

    def test_every_rule_is_used(self):
        unused = sorted(rules() - make_icons.used_names())
        self.assertEqual(unused, [], "Icons no longer used: run scripts/make_icons.py (see its top).")

    def test_the_font_comes_only_from_packages_that_may_be_copied(self):
        # Flaticon's CDN and their packages from 2.3.0 on may not be copied into this repository
        self.assertEqual([address.rsplit("/", 1)[1] for address, _ in make_icons.SOURCES.values()],
                         ["flaticon-uicons-2.2.0.tgz", "lucide-static-1.98.0.tgz"])
        css = ICONS_CSS.read_text(encoding="utf-8")
        for name in make_icons.LUCIDE:
            with self.subTest(icon=name):
                self.assertRegex(css, rf'\.{name}:before {{ content: "\\fa0\d"; }}')

    def test_put_together_names_are_found_and_unknown_ones_stop_the_script(self):
        self.assertIn("fi-rr-angle-small-down", rules())
        self.assertIn("fi-rr-angle-small-right", rules())
        self.assertEqual(make_icons.BEGINNING.findall("`fi fi-rr-arrow-${way}`"), ["fi-rr-arrow-"])
        self.assertEqual(make_icons.BEGINNING.findall('"fi-rr-" + name'), ["fi-rr-"])
        self.assertEqual(make_icons.BEGINNING.findall("/^fi-rr-[a-z0-9-]+$/"), [])

    def test_the_font_is_small_and_has_its_licence(self):
        self.assertEqual(FONT.read_bytes()[:4], b"wOF2")
        self.assertLess(FONT.stat().st_size, 60_000)
        licence = (FONT.parent / "LICENSE.txt").read_text(encoding="utf-8")
        for words in ("MIT License", "ISC License", "Lucide Icons and Contributors", "Cole Bemis"):
            self.assertIn(words, licence)
        self.assertIn("MIT License", (SITE / "static" / "js" / "chart.LICENSE.txt").read_text(encoding="utf-8"))

    def test_the_stylesheet_keeps_icons_invisible_until_the_font_is_there(self):
        css = ICONS_CSS.read_text(encoding="utf-8")
        self.assertIn("font-display: block;", css)
        self.assertIn("min-width: 1em;", css)  # an icon has its size before the font: nothing moves when it arrives
        self.assertIn("contain: layout;", css)
        self.assertIn('url("../fonts/uicons/uicons-regular-rounded.woff2")', css)

    def test_chart_js_names_no_source_map(self):
        # collectstatic (manifest storage) fails for a source map that is not there
        self.assertNotIn(b"sourceMappingURL", (SITE / "static" / "js" / "chart.umd.min.js").read_bytes())


class NothingFromElsewhereTests(SimpleTestCase):
    def test_the_check_itself(self):
        for bad in ('<script src="https://cdn.example.org/a.js"></script>',
                    '<link rel="stylesheet" media="print" href="//cdn.example.org/a.css">',
                    "@font-face { src: url('https://cdn.example.org/a.woff2'); }",
                    '<iframe width="1" src="https://example.org/"></iframe>',
                    's.src = "https://example.org/a.js";'):
            with self.subTest(bad=bad):
                self.assertEqual(len(loaded_from_elsewhere(bad)), 1)
        self.assertEqual(loaded_from_elsewhere('<a href="https://example.org/">a link</a>'), [])

    def test_no_template_stylesheet_or_script_loads_from_another_server(self):
        files = [*SITE.rglob("*.html"), *(SITE / "static").rglob("*.css"), *(SITE / "static").rglob("*.js")]
        for path in files:
            if path.name.endswith(".min.js") or path.name.endswith(".min.css") or "vendor" in path.parts:
                continue  # other people's code, kept as it came
            with self.subTest(file=path.name):
                self.assertEqual(loaded_from_elsewhere(path.read_text(encoding="utf-8")), [])


class OpenedPageTests(PageBehaviourCase):
    def test_the_home_page_and_a_tool_page_load_only_from_us(self):
        for address in ("/", reverse("tool_classify")):
            with self.subTest(page=address):
                response = self.client.get(address)
                self.assertEqual(response.status_code, 200)
                page = response.content.decode()
                self.assertEqual(loaded_from_elsewhere(page), [])
                self.assertIn("css/icons.css", page)
                self.assertIn('rel="preload" as="font"', page)
                self.assertNotIn("icons-ready", page)
                self.assertIn("https://www.flaticon.com/uicons", page)
        self.assertIn("js/chart.umd.min.js", page)
