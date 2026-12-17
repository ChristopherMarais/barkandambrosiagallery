"""
Regression tests for the 5-item UI/UX polish batch:
1. Dark-grey search cancel icon (`::-webkit-search-cancel-button`) sitewide in input.css and built style.css.
2. Classifier unrecognised detection dots render with white fill (`#ffffff`) and crisp black border (`#111827`).
3. Immediate, reliable loading feedback on section tab switches (e.g., Identify -> Data) in page_tabs.js,
   clearing cleanly on pageshow / bfcache and ignoring same-page hash anchors.
4. Every collapsible `<details>` section in Settings pages (`game_settings.html`, `game_scoring.html`,
   `accounts/access.html`, `site_notice.html`) starts collapsed by default.
5. Game Home Play button uses the standard light-grey `.btn-main` theme styling without the dark `.play-cta` override.
"""
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
import subprocess

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app.models import GameReport
from beetlesgallery.beetles_app.test_game import GameCase

REPO_ROOT = Path(settings.BASE_DIR)
STATIC_CSS = REPO_ROOT / "beetlesgallery" / "static" / "css"
STATIC_JS = REPO_ROOT / "beetlesgallery" / "static" / "js"
TEMPLATES = REPO_ROOT / "beetlesgallery" / "templates"


class _DetailsCollector(HTMLParser):
    """Collects opening `<details ...>` attribute dictionaries from rendered HTML."""

    def __init__(self):
        super().__init__()
        self.details = []

    def handle_starttag(self, tag, attrs):
        if tag == "details":
            self.details.append(dict(attrs))


class SearchClearAndThemeCssTests(SimpleTestCase):
    def test_search_cancel_button_is_styled_dark_grey_in_input_and_built_css(self):
        input_css = (STATIC_CSS / "input.css").read_text(encoding="utf-8")
        built_css = (STATIC_CSS / "style.css").read_text(encoding="utf-8")

        for label, css in (("input.css", input_css), ("style.css", built_css)):
            with self.subTest(stylesheet=label):
                self.assertIn('input[type="search"]::-webkit-search-cancel-button {', css)
                start = css.index('input[type="search"]::-webkit-search-cancel-button {')
                rule = css[start:css.index("}", start)]
                self.assertIn("appearance: none;", rule)
                self.assertIn("cursor: pointer;", rule)
                self.assertIn("background-color: var(--color-gray-700);", rule)

                hover_selector = 'input[type="search"]::-webkit-search-cancel-button:hover {'
                self.assertIn(hover_selector, css)
                h_start = css.index(hover_selector)
                hover_rule = css[h_start:css.index("}", h_start)]
                self.assertIn("background-color: var(--color-gray-900);", hover_rule)

        self.assertIn("--color-gray-700: #374151;", built_css)
        self.assertIn("--color-gray-900: #111827;", built_css)


class ClassifierUnrecognisedDotTests(SimpleTestCase):
    def test_unrecognised_detection_dot_has_white_fill_and_black_border(self):
        html = (TEMPLATES / "beetles" / "tool_classify.html").read_text(encoding="utf-8")
        self.assertNotIn("0 0 0 1px #ffffff, 0 0 0 2px #111827", html)
        dot_block_start = html.index("const dot = document.createElement('span');")
        dot_block = html[dot_block_start:dot_block_start + 500]
        self.assertIn("if (isUnrecognised(det))", dot_block)
        self.assertIn("dot.style.backgroundColor = '#ffffff';", dot_block)
        self.assertIn("dot.style.border = '1.5px solid #111827';", dot_block)
        self.assertIn("dot.style.backgroundColor = getDetectionColor(det);", dot_block)
        # Keep double-stroke canvas bounding box legibility intact on light and dark photos
        self.assertIn("rgba(255, 255, 255, 0.9)", html)
        self.assertIn("rgba(17, 24, 39, 0.9)", html)
        self.assertIn("rgba(0, 0, 0, 0.4)", html)


class PageTabsLoadingFeedbackTests(SimpleTestCase):
    def test_page_tabs_js_syntax_and_immediate_tab_switch_loading_in_node(self):
        js_path = STATIC_JS / "page_tabs.js"
        js = js_path.read_text(encoding="utf-8")
        self.assertIn("const PROGRESS_GRACE_MS = 40;", js)
        self.assertIn("const SPINNER_GRACE_MS = 100;", js)
        self.assertIn("showPageLoading(true);", js)

        node = shutil.which("node")
        if not node:
            return

        subprocess.run([node, "--check", str(js_path)], check=True, capture_output=True, text=True)

        probe = r"""
        const fs = require("fs");
        const src = fs.readFileSync(process.argv[1], "utf8");

        function makeClassList(initial = []) {
          const set = new Set(initial);
          return {
            add: (...c) => c.forEach((x) => set.add(x)),
            remove: (...c) => c.forEach((x) => set.delete(x)),
            toggle: (x, force) => {
              if (force === undefined) {
                if (set.has(x)) { set.delete(x); return false; }
                set.add(x); return true;
              }
              if (force) set.add(x); else set.delete(x);
              return !!force;
            },
            contains: (x) => set.has(x),
          };
        }

        function makeEl(tag, opts = {}) {
          const listeners = {};
          const attrs = Object.assign({}, opts.attrs || {});
          const el = {
            tagName: tag.toUpperCase(),
            id: opts.id || "",
            hidden: !!opts.hidden,
            dataset: Object.assign({}, opts.dataset || {}),
            style: {},
            classList: makeClassList(opts.classes || []),
            offsetLeft: opts.offsetLeft || 0,
            offsetWidth: opts.offsetWidth || 80,
            offsetHeight: opts.offsetHeight || 32,
            textContent: opts.textContent || "",
            children: [],
            parentNode: null,
            firstChild: null,
            target: "",
            getAttribute: (k) => (k in attrs ? attrs[k] : null),
            hasAttribute: (k) => k in attrs,
            setAttribute: (k, v) => { attrs[k] = String(v); },
            removeAttribute: (k) => { delete attrs[k]; },
            getClientRects: () => [{ width: 80, height: 32 }],
            insertBefore: (child, ref) => {
              child.parentNode = el;
              el.children.unshift(child);
              el.firstChild = el.children[0] || null;
              return child;
            },
            appendChild: (child) => {
              child.parentNode = el;
              el.children.push(child);
              el.firstChild = el.children[0] || null;
              return child;
            },
            removeChild: (child) => {
              el.children = el.children.filter((c) => c !== child);
              el.firstChild = el.children[0] || null;
              child.parentNode = null;
            },
            querySelectorAll: (sel) => {
              if (sel === ".tab-segment") return el.children.filter((c) => c.classList.contains("tab-segment"));
              if (sel === 'link[rel~="icon"]') return el.children.filter((c) => c.tagName === "LINK");
              return [];
            },
            querySelector: (sel) => {
              if (sel === '.tab-segment[aria-current="page"]') {
                return el.children.find((c) => c.getAttribute("aria-current") === "page") || null;
              }
              if (sel === ".tab-segment.tab-segment-active") {
                return el.children.find((c) => c.classList.contains("tab-segment-active")) || null;
              }
              return null;
            },
            closest: (sel) => {
              if (sel === "a[href]" && el.tagName === "A" && el.hasAttribute("href")) return el;
              return null;
            },
            addEventListener: (type, fn) => {
              listeners[type] = listeners[type] || [];
              listeners[type].push(fn);
            },
            dispatch: (type, event) => {
              (listeners[type] || []).forEach((fn) => fn(event));
            },
          };
          return el;
        }

        const bar = makeEl("div", { id: "nav-progress" });
        const overlay = makeEl("div", { id: "nav-loading-indicator", hidden: true });
        const favicon = makeEl("link", { id: "site-favicon", attrs: { rel: "icon", href: "/static/img/IMG_5557.PNG" } });
        const head = makeEl("head");
        head.appendChild(favicon);

        const nav = makeEl("nav", { classes: ["tab-segmented-group"] });
        const tabIdentify = makeEl("a", {
          classes: ["tab-segment", "tab-segment-active"],
          attrs: { href: "/tools/classify/", "aria-current": "page", "data-testid": "tab-ai-identify" },
          offsetLeft: 0, offsetWidth: 90, textContent: "Identify",
        });
        const tabData = makeEl("a", {
          classes: ["tab-segment", "tab-segment-inactive"],
          attrs: { href: "/tools/predictions/", "data-testid": "tab-ai-predictions" },
          offsetLeft: 94, offsetWidth: 70, textContent: "Data",
        });
        nav.appendChild(tabIdentify);
        nav.appendChild(tabData);

        const samePageAnchor = makeEl("a", {
          attrs: { href: "/tools/classify/#details" },
          textContent: "Jump",
        });

        const docListeners = {};
        const winListeners = {};
        const savedStore = {};

        global.sessionStorage = {
          getItem: (k) => (k in savedStore ? savedStore[k] : null),
          setItem: (k, v) => { savedStore[k] = String(v); },
          removeItem: (k) => { delete savedStore[k]; },
        };
        global.requestAnimationFrame = (fn) => fn();
        global.Image = function () {};
        global.window = {
          location: new URL("https://example.org/tools/classify/"),
          matchMedia: () => ({ matches: false }),
          addEventListener: (t, fn) => { (winListeners[t] = winListeners[t] || []).push(fn); },
        };
        global.document = {
          readyState: "complete",
          head,
          getElementById: (id) => ({ "nav-progress": bar, "nav-loading-indicator": overlay, "site-favicon": favicon }[id] || null),
          querySelector: (sel) => (sel === 'link[rel~="icon"]' ? favicon : null),
          querySelectorAll: (sel) => (sel === ".tab-segmented-group" ? [nav] : []),
          createElement: (tag) => makeEl(tag),
          addEventListener: (t, fn) => { (docListeners[t] = docListeners[t] || []).push(fn); },
        };

        eval(src);

        // 1. Clicking "Data" from "Identify" triggers immediate loading overlay + progress hairline (0ms)
        const clickDataEvent = { defaultPrevented: false, button: 0, metaKey: false, ctrlKey: false, shiftKey: false, altKey: false, target: tabData };
        tabData.dispatch("click", clickDataEvent);
        (docListeners.click || []).forEach((fn) => fn(clickDataEvent));

        const afterTabClick = {
          progressLoading: bar.classList.contains("is-loading"),
          overlayHidden: overlay.hidden,
          overlayVisible: overlay.classList.contains("is-visible"),
        };

        // 2. pageshow (bfcache / back navigation) clears loading state cleanly
        (winListeners.pageshow || []).forEach((fn) => fn({ persisted: true }));
        const afterPageShow = {
          progressLoading: bar.classList.contains("is-loading"),
          overlayHidden: overlay.hidden,
          overlayVisible: overlay.classList.contains("is-visible"),
        };

        // 3. Same-page hash link does not trigger a stuck loading overlay
        const clickHashEvent = { defaultPrevented: false, button: 0, metaKey: false, ctrlKey: false, shiftKey: false, altKey: false, target: samePageAnchor };
        (docListeners.click || []).forEach((fn) => fn(clickHashEvent));
        const afterHashClick = {
          progressLoading: bar.classList.contains("is-loading"),
          overlayHidden: overlay.hidden,
          overlayVisible: overlay.classList.contains("is-visible"),
        };

        process.stdout.write(JSON.stringify({ afterTabClick, afterPageShow, afterHashClick }));
        process.exit(0);
        """
        res = subprocess.run([node, "-e", probe, str(js_path)], check=True, capture_output=True, text=True)
        data = json.loads(res.stdout)
        self.assertEqual(data["afterTabClick"], {"progressLoading": True, "overlayHidden": False, "overlayVisible": True})
        self.assertEqual(data["afterPageShow"], {"progressLoading": False, "overlayHidden": True, "overlayVisible": False})
        self.assertEqual(data["afterHashClick"], {"progressLoading": False, "overlayHidden": True, "overlayVisible": False})


class SettingsDetailsCollapsedAndPlayButtonTests(GameCase):
    def test_settings_templates_have_no_unconditional_open_details(self):
        unconditional_open = re.compile(r"<details\b[^>]*\sopen(?=[\s>])")
        for rel in (
            "beetles/game_settings.html",
            "beetles/game_scoring.html",
            "accounts/access.html",
            "beetles/site_notice.html",
        ):
            src = (TEMPLATES / rel).read_text(encoding="utf-8")
            # Strip Django {% if ... %}...{% endif %} blocks so only unconditional `open` attributes are matched
            without_conditionals = re.sub(r"\{%\s*if\b.*?\{%\s*endif\s*%\}", "", src, flags=re.S)
            with self.subTest(template=rel):
                self.assertIsNone(unconditional_open.search(without_conditionals), f"Unconditional <details open> in {rel}")

    def test_game_settings_and_scoring_render_all_details_collapsed_by_default(self):
        roi = self.roi(self.t_affinis)
        GameReport.objects.create(roi=roi, reporter=self.user, reason="bad_box", note="test report")
        self.client.force_login(self.superuser)

        # Default /game/settings/ load: every <details> starts collapsed (zero `open`)
        settings_html = self.client.get(reverse("game_settings")).content.decode("utf-8")
        collector = _DetailsCollector()
        collector.feed(settings_html)
        self.assertEqual(len(collector.details), 5)
        self.assertEqual([d for d in collector.details if "open" in d], [])

        # Sorting or paging reports keeps only the reports section open
        sorted_html = self.client.get(reverse("game_settings") + "?reports_sort=reporter").content.decode("utf-8")
        sorted_collector = _DetailsCollector()
        sorted_collector.feed(sorted_html)
        self.assertEqual([d.get("id") for d in sorted_collector.details if "open" in d], ["reports"])

        # Default /game/scoring/ load: all 12 collapsible sections start collapsed
        scoring_html = self.client.get(reverse("game_scoring")).content.decode("utf-8")
        scoring_collector = _DetailsCollector()
        scoring_collector.feed(scoring_html)
        self.assertEqual(len(scoring_collector.details), 12)
        self.assertEqual([d for d in scoring_collector.details if "open" in d], [])

        # Permissions (/tools/access/) keeps every <details> collapsed by default
        access_html = self.client.get(reverse("access_switches")).content.decode("utf-8")
        access_collector = _DetailsCollector()
        access_collector.feed(access_html)
        self.assertEqual([d for d in access_collector.details if "open" in d], [])

    def test_game_home_play_button_uses_btn_main_without_dark_play_cta_override(self):
        self.client.force_login(self.user)
        html = self.client.get(reverse("game_home")).content.decode("utf-8")
        self.assertNotIn("play-cta", html)
        self.assertNotIn("background-color: #374151;", html)
        play_idx = html.index('data-testid="play"')
        play_tag = html[html.rfind("<a", 0, play_idx):html.index(">", play_idx) + 1]
        self.assertIn("btn-main", play_tag)
        self.assertIn("gh-play-btn", play_tag)
