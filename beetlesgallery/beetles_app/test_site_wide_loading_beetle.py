"""
Comprehensive tests for site-wide spinning beetle browser-tab favicon coverage and behavior:
1. Every page across the website (including Django admin) renders `<link id="site-favicon"` and loads
   `js/page_tabs.js` synchronously (without `defer`) so inline startup hydration scripts and network
   tracking work immediately.
2. Live Node.js DOM/runtime tests of `beetlesgallery/static/js/page_tabs.js`:
   - Immediate frame pre-baking at script init (not waiting for `window.load`) and same-origin vs.
     cross-origin CORS handling plus non-throwing SVG fallback.
   - Ref-counted overlapping `fetch` calls and `XMLHttpRequest` calls keep the beetle spinning until
     all active requests settle, then restore the original favicon cleanly.
   - Short grace timer avoids flickering on fast cached responses.
   - Silent background prefetch / heartbeat / warm / keepalive / aborted / cross-origin requests do
     not falsely spin the tab favicon.
   - Navigable `<a>` clicks (including non-sidenav/non-tab links) and non-AJAX `GET` and `POST` form
     submissions trigger immediate tab loading, while AJAX, `_blank`, and file-download forms are skipped.
   - `prefers-reduced-motion: reduce` keeps the favicon static.
   - `pageshow` (bfcache restore) resets all loading sources and restores the original favicon cleanly.
   - Safety ceiling timer prevents a forgotten loading state from spinning indefinitely.
3. Silent background prefetch tagging across game and browser JS/templates.
"""
import json
from pathlib import Path
import re
import shutil
import subprocess

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app.models import PlayerScore
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

REPO_ROOT = Path(settings.BASE_DIR)
TEMPLATES = REPO_ROOT / "beetlesgallery" / "templates"
STATIC_JS = REPO_ROOT / "beetlesgallery" / "static" / "js"


class SiteWideFaviconTemplateAuditTests(SimpleTestCase):
    def test_base_and_admin_base_include_favicon_and_non_deferred_page_tabs(self):
        for rel in ("base.html", "admin/base_site.html"):
            with self.subTest(template=rel):
                src = (TEMPLATES / rel).read_text(encoding="utf-8")
                self.assertIn('id="site-favicon"', src)
                self.assertIn("img/IMG_5557.PNG", src)
                tag = next(
                    (line for line in src.splitlines() if "js/page_tabs.js" in line and "<script" in line),
                    None,
                )
                self.assertIsNotNone(tag, f"{rel} must load js/page_tabs.js")
                self.assertNotIn("defer", tag, f"{rel} must load page_tabs.js without defer")
                self.assertNotIn("async", tag, f"{rel} must load page_tabs.js without async")

    def test_every_page_template_extends_base_or_admin_base(self):
        extends_re = re.compile(r'\{%\s*extends\s+(?:[a-zA-Z0-9_]+\|default:)?["\']([^"\']+)["\']')
        partial_exceptions = {
            "base.html",
            "admin/base_site.html",
            "accounts/field.html",
            "accounts/password_reset_email.html",
        }
        missing = []
        for path in sorted(TEMPLATES.rglob("*.html")):
            rel = path.relative_to(TEMPLATES).as_posix()
            if rel in partial_exceptions or "/includes/" in rel or rel.startswith("emails/"):
                continue
            head = "\n".join(path.read_text(encoding="utf-8").splitlines()[:12])
            match = extends_re.search(head)
            parent = match.group(1) if match else None
            if parent not in ("base.html", "admin/base_site.html", "lab/table_page.html"):   # the last one extends base.html, and is checked here too
                missing.append(f"{rel} -> {parent}")
        self.assertEqual(missing, [], "Page templates missing base.html or admin/base_site.html: " + ", ".join(missing))

    def test_silent_background_prefetches_and_heartbeats_are_tagged(self):
        expectations = [
            (TEMPLATES / "beetles" / "game_play.html", "X-Background-Prefetch"),
            (STATIC_JS / "fact_game.js", "X-Background-Prefetch"),
            (STATIC_JS / "morph_game.js", "X-Background-Prefetch"),
            (STATIC_JS / "orient_game.js", "X-Background-Prefetch"),
            (TEMPLATES / "beetles" / "taxonomy_browser.html", "X-Background-Prefetch"),
            (TEMPLATES / "beetles" / "taxonomy_browser.html", "X-Silent-Loading"),
            (TEMPLATES / "beetles" / "bulk_validate.html", "X-Background-Prefetch"),
            (TEMPLATES / "beetles" / "image_browser.html", "X-Background-Prefetch"),
            (TEMPLATES / "beetles" / "tool_annotate.html", "X-Silent-Loading"),
            (TEMPLATES / "beetles" / "data_management.html", "X-Silent-Loading"),
            (TEMPLATES / "beetles" / "taxonomy_data.html", "X-Silent-Loading"),
            (TEMPLATES / "beetles" / "upload_predictions.html", "X-Silent-Loading"),
        ]
        for path, marker in expectations:
            with self.subTest(file=path.name, marker=marker):
                self.assertIn(marker, path.read_text(encoding="utf-8"))


class SiteWideRenderedRouteFaviconTests(PageBehaviourCase):
    def test_every_main_route_renders_site_favicon_and_page_tabs(self):
        taxon = make_taxon(valid_species_id="FAV-1", scientific_name="Faviconus testus", genus="Faviconus")
        img = make_image()
        roi = make_beetle(image=img, taxon=taxon, bbox="validated")

        public_routes = [
            ("landing", reverse("image_browser")),
            ("browse", reverse("beetles_image_browser")),
            ("interactions", reverse("interactions_preview")),
            ("login", reverse("login")),
            ("signup", reverse("signup")),
            ("password_reset", reverse("password_reset")),
            ("privacy", reverse("privacy")),
            ("team", reverse("team")),
        ]
        for label, url in public_routes:
            with self.subTest(route=label, url=url):
                res = self.client.get(url)
                self.assertEqual(res.status_code, 200, f"{label} ({url}) returned {res.status_code}")
                html = res.content.decode("utf-8")
                self.assertIn('id="site-favicon"', html)
                self.assertIn("page_tabs.js", html)

        self.client.force_login(self.superuser)
        PlayerScore.objects.update_or_create(
            player=self.superuser, defaults={"score": 100000, "rating": 0.99, "accuracy": 0.99, "judged": 200},
        )
        authed_routes = [
            ("detail", reverse("beetle_detail", args=[roi.id])),
            ("images_data", reverse("images_data")),
            ("taxonomy", reverse("taxonomy_browser")),
            ("taxonomy_edit", reverse("taxonomy_edit")),
            ("taxonomy_data", reverse("taxonomy_data")),
            ("taxonomy_species_focus", f"{reverse('taxonomy_browser')}?species={taxon.valid_species_id}"),
            ("classify", reverse("tool_classify")),
            ("key", reverse("ai_key")),
            ("annotate", reverse("tool_annotate")),
            ("bulk_validate", reverse("bulk_validate")),
            ("upload_predictions", reverse("upload_predictions")),
            ("data_management", reverse("data_management")),
            ("game_home", reverse("game_home")),
            ("game_play_mixed", reverse("game_play", args=["mixed"])),
            ("orient_game", reverse("orient_game")),
            ("morph_game", reverse("morph_game")),
            ("fact_game", reverse("fact_game")),
            ("game_leaderboard", reverse("game_leaderboard")),
            ("game_history", reverse("game_history")),
            ("game_settings", reverse("game_settings")),
            ("my_account", reverse("my_account")),
            ("admin_index", reverse("admin:index")),
        ]
        for label, url in authed_routes:
            with self.subTest(route=label, url=url):
                res = self.client.get(url)
                self.assertEqual(res.status_code, 200, f"{label} ({url}) returned {res.status_code}")
                html = res.content.decode("utf-8")
                self.assertIn('id="site-favicon"', html)
                self.assertIn("page_tabs.js", html)


class PageTabsFaviconRuntimeTests(SimpleTestCase):
    def _require_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed in this environment")
        return node

    def test_page_tabs_js_syntax_check(self):
        node = self._require_node()
        js_path = STATIC_JS / "page_tabs.js"
        subprocess.run([node, "--check", str(js_path)], check=True, capture_output=True, text=True)

    def test_favicon_runtime_refcount_fetch_xhr_forms_reduced_motion_and_pageshow(self):
        node = self._require_node()
        js_path = STATIC_JS / "page_tabs.js"

        probe = r"""
        const fs = require("fs");
        const vm = require("vm");
        const src = fs.readFileSync(process.argv[1], "utf8");

        function runScenario(config) {
          const cfg = Object.assign({
            faviconHref: "/static/img/IMG_5557.PNG",
            reducedMotion: false,
            imageBehavior: "ok", // "ok" | "fail-once" | "fail-always"
            readyState: "loading",
          }, config || {});

          let now = 0;
          let nextTimerId = 1;
          const timers = new Map();

          function fakeSetTimeout(fn, ms) {
            const id = nextTimerId++;
            timers.set(id, { id, fn, at: now + Math.max(0, ms || 0), interval: null });
            return id;
          }
          function fakeClearTimeout(id) {
            timers.delete(id);
          }
          function fakeSetInterval(fn, ms) {
            const id = nextTimerId++;
            const step = Math.max(1, ms || 1);
            timers.set(id, { id, fn, at: now + step, interval: step });
            return id;
          }
          function fakeClearInterval(id) {
            timers.delete(id);
          }
          function advance(ms) {
            const target = now + ms;
            while (true) {
              let earliest = null;
              for (const t of timers.values()) {
                if (t.at <= target && (!earliest || t.at < earliest.at || (t.at === earliest.at && t.id < earliest.id))) {
                  earliest = t;
                }
              }
              if (!earliest) break;
              now = earliest.at;
              if (earliest.interval !== null) {
                earliest.at = now + earliest.interval;
              } else {
                timers.delete(earliest.id);
              }
              earliest.fn();
            }
            now = target;
          }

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

          let frameDrawCounter = 0;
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
              target: opts.target || "",
              method: opts.method || "",
              action: opts.action || "",
              href: attrs.href || "",
              rel: attrs.rel || "",
              type: attrs.type || "",
              getAttribute: (k) => (k in attrs ? attrs[k] : null),
              hasAttribute: (k) => k in attrs,
              setAttribute: (k, v) => {
                attrs[k] = String(v);
                if (k === "href") el.href = String(v);
                if (k === "rel") el.rel = String(v);
                if (k === "type") el.type = String(v);
              },
              removeAttribute: (k) => { delete attrs[k]; },
              getClientRects: () => [{ width: 80, height: 32 }],
              insertBefore: (child) => {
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
                if (sel === 'link[rel~="icon"]') return el.children.filter((c) => c.tagName === "LINK");
                return [];
              },
              querySelector: () => null,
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
            if (tag.toLowerCase() === "canvas") {
              el.width = 0;
              el.height = 0;
              el.getContext = () => ({
                drawImage: () => {},
                clearRect: () => {},
                save: () => {},
                translate: () => {},
                rotate: () => {},
                restore: () => {},
              });
              el.toDataURL = () => `data:image/png;base64,FRAME_${++frameDrawCounter}`;
            }
            return el;
          }

          const bar = makeEl("div", { id: "nav-progress" });
          const overlay = makeEl("div", { id: "nav-loading-indicator", hidden: true });
          const initialFavicon = makeEl("link", { id: "site-favicon", attrs: { rel: "icon", href: cfg.faviconHref } });
          const head = makeEl("head");
          head.appendChild(initialFavicon);

          const currentFaviconHref = () => {
            const links = head.querySelectorAll('link[rel~="icon"]');
            return links.length ? (links[links.length - 1].href || links[links.length - 1].getAttribute("href")) : null;
          };

          const imageAttempts = [];
          let imgLoadCount = 0;
          function FakeImage() {
            const inst = {
              crossOrigin: undefined,
              complete: false,
              naturalWidth: 0,
              naturalHeight: 0,
              onload: null,
              onerror: null,
              removeAttribute: (name) => {
                if (name === "crossorigin") inst.crossOrigin = undefined;
              },
            };
            Object.defineProperty(inst, "src", {
              set(val) {
                this._src = val;
                imgLoadCount += 1;
                imageAttempts.push({ src: val, crossOrigin: this.crossOrigin });
                const attemptNum = imgLoadCount;
                fakeSetTimeout(() => {
                  if (cfg.imageBehavior === "fail-always" || (cfg.imageBehavior === "fail-once" && attemptNum === 1)) {
                    this.complete = true;
                    this.naturalWidth = 0;
                    this.naturalHeight = 0;
                    if (this.onerror) this.onerror();
                  } else {
                    this.complete = true;
                    this.naturalWidth = 64;
                    this.naturalHeight = 64;
                    if (this.onload) this.onload();
                  }
                }, 5);
              },
              get() { return this._src; },
            });
            return inst;
          }

          const fetchResolvers = [];
          function rawFetch(input, init) {
            return new Promise((resolve, reject) => {
              fetchResolvers.push({ input, init, resolve, reject });
            });
          }

          const xhrInstances = [];
          function FakeXHR() {
            this._listeners = {};
            this._headers = {};
            xhrInstances.push(this);
          }
          FakeXHR.prototype.open = function (method, url) {
            this._method = method;
            this._url = url;
          };
          FakeXHR.prototype.setRequestHeader = function (k, v) {
            this._headers[k] = v;
          };
          FakeXHR.prototype.addEventListener = function (t, fn) {
            this._listeners[t] = this._listeners[t] || [];
            this._listeners[t].push(fn);
          };
          FakeXHR.prototype.removeEventListener = function (t, fn) {
            if (!this._listeners[t]) return;
            this._listeners[t] = this._listeners[t].filter((x) => x !== fn);
          };
          FakeXHR.prototype.send = function () {};
          FakeXHR.prototype._finish = function () {
            (this._listeners.loadend || []).slice().forEach((fn) => fn());
          };

          const docListeners = {};
          const winListeners = {};
          const savedStore = {};

          const sandbox = {
            URL,
            Set,
            Map,
            Array,
            Object,
            String,
            Number,
            Boolean,
            Math,
            Date: { now: () => now },
            JSON,
            Promise,
            Error,
            encodeURIComponent,
            setTimeout: fakeSetTimeout,
            clearTimeout: fakeClearTimeout,
            setInterval: fakeSetInterval,
            clearInterval: fakeClearInterval,
            requestAnimationFrame: (fn) => fn(),
            Image: FakeImage,
            sessionStorage: {
              getItem: (k) => (k in savedStore ? savedStore[k] : null),
              setItem: (k, v) => { savedStore[k] = String(v); },
              removeItem: (k) => { delete savedStore[k]; },
            },
            document: {
              readyState: cfg.readyState,
              head,
              getElementById: (id) => {
                if (id === "nav-progress") return bar;
                if (id === "nav-loading-indicator") return overlay;
                if (id === "site-favicon") {
                  const links = head.querySelectorAll('link[rel~="icon"]');
                  return links.length ? links[links.length - 1] : null;
                }
                return null;
              },
              querySelector: (sel) => {
                if (sel === 'link[rel~="icon"]') {
                  const links = head.querySelectorAll('link[rel~="icon"]');
                  return links.length ? links[links.length - 1] : null;
                }
                return null;
              },
              querySelectorAll: () => [],
              createElement: (tag) => makeEl(tag),
              addEventListener: (t, fn) => { (docListeners[t] = docListeners[t] || []).push(fn); },
            },
          };

          const win = {
            location: new URL("https://example.org/taxonomy/"),
            matchMedia: () => ({ matches: cfg.reducedMotion }),
            addEventListener: (t, fn) => { (winListeners[t] = winListeners[t] || []).push(fn); },
            fetch: rawFetch,
            XMLHttpRequest: FakeXHR,
          };
          sandbox.window = win;
          sandbox.self = win;
          sandbox.globalThis = win;

          vm.runInNewContext(src, sandbox);
          if (cfg.readyState === "loading") {
            sandbox.document.readyState = "interactive";
            (docListeners.DOMContentLoaded || []).forEach((fn) => fn());
          }

          return {
            win,
            docListeners,
            winListeners,
            head,
            bar,
            overlay,
            makeEl,
            advance,
            currentFaviconHref,
            imageAttempts,
            fetchResolvers,
            xhrInstances,
            flushPromises: () => new Promise((r) => setImmediate(r)),
          };
        }

        async function main() {
          const out = {};

          // 1. Pre-baking at init (before window.load) + same-origin omits crossOrigin
          {
            const env = runScenario({ readyState: "loading" });
            out.prebakeStartedAtInit = env.imageAttempts.length === 1;
            out.sameOriginCrossOrigin = env.imageAttempts[0].crossOrigin === undefined;
            env.advance(10); // image finishes baking without window.load ever firing

            // 2. Overlapping ref-counted fetch calls keep spinning until ALL finish
            const p1 = env.win.fetch("/taxonomy/tree-data/");
            const p2 = env.win.fetch("/taxonomy/overview/");
            env.advance(50); // inside 80ms grace timer -> no flicker yet
            out.beforeGraceHref = env.currentFaviconHref();
            env.advance(50); // now past 80ms -> spinning!
            const spinHref1 = env.currentFaviconHref();
            out.duringBothFetchesSpinning = spinHref1.startsWith("data:image/png;base64,FRAME_");

            // Resolve first fetch while second is still pending -> MUST keep spinning
            env.fetchResolvers[0].resolve({ ok: true });
            await p1;
            await env.flushPromises();
            env.advance(180);
            const spinHref2 = env.currentFaviconHref();
            out.stillSpinningAfterFirstFinishes =
              spinHref2.startsWith("data:image/png;base64,FRAME_") && spinHref2 !== spinHref1;

            // Resolve second fetch -> MUST stop and restore original favicon cleanly
            env.fetchResolvers[1].resolve({ ok: true });
            await p2;
            await env.flushPromises();
            out.restoredAfterAllFetches = env.currentFaviconHref() === "/static/img/IMG_5557.PNG";

            // 3. Fast cached fetch (<80ms) causes ZERO flicker
            const pFast = env.win.fetch("/taxonomy/species/1/");
            env.advance(30);
            env.fetchResolvers[2].resolve({ ok: true });
            await pFast;
            await env.flushPromises();
            env.advance(200);
            out.fastFetchNoFlicker = env.currentFaviconHref() === "/static/img/IMG_5557.PNG";

            // 4. Silent background prefetches / keepalive / aborted / cross-origin do NOT spin
            const silentCalls = [
              env.win.fetch("/game/source/next/", { method: "POST", headers: { "X-Background-Prefetch": "1" } }),
              env.win.fetch("/api/v1/image-assets/1/heartbeat/", { method: "POST", headers: { "X-Silent-Loading": "1" } }),
              env.win.fetch("/game/api/round/abc/upcoming/?index=0"),
              env.win.fetch("/game/api/round/abc/prepare/?index=0"),
              env.win.fetch("/tools/classify/warm/", { method: "POST", keepalive: true }),
              env.win.fetch("/taxonomy/tree-data/", { signal: { aborted: true } }),
              env.win.fetch("https://cdn.other.example/data.json"),
            ];
            env.advance(300);
            out.silentRequestsStayStatic = env.currentFaviconHref() === "/static/img/IMG_5557.PNG";
            env.fetchResolvers.slice(3).forEach((r) => r.resolve({ ok: true }));
            await Promise.all(silentCalls);
            await env.flushPromises();

            // 5. XMLHttpRequest tracking (normal spins, X-Silent-Loading skipped)
            const xhr1 = new env.win.XMLHttpRequest();
            xhr1.open("POST", "/upload/");
            xhr1.send();
            env.advance(100);
            out.xhrSpins = env.currentFaviconHref().startsWith("data:image/png;base64,FRAME_");
            xhr1._finish();
            out.xhrRestores = env.currentFaviconHref() === "/static/img/IMG_5557.PNG";

            const xhrSilent = new env.win.XMLHttpRequest();
            xhrSilent.open("POST", "/upload/");
            xhrSilent.setRequestHeader("X-Silent-Loading", "1");
            xhrSilent.send();
            env.advance(200);
            out.silentXhrStatic = env.currentFaviconHref() === "/static/img/IMG_5557.PNG";
            xhrSilent._finish();

            // 6. Regular <a> link click triggers tab favicon IMMEDIATELY (0ms)
            const cardLink = env.makeEl("a", { attrs: { href: "/beetles/123/" } });
            (env.docListeners.click || []).forEach((fn) => fn({
              defaultPrevented: false, button: 0, metaKey: false, ctrlKey: false, shiftKey: false, altKey: false, target: cardLink,
            }));
            out.regularLinkImmediateFavicon = env.currentFaviconHref().startsWith("data:image/png;base64,FRAME_");
            env.win.hidePageLoading();
            out.hidePageLoadingRestores = env.currentFaviconHref() === "/static/img/IMG_5557.PNG";

            // 7. Non-AJAX POST form submission triggers tab loading; AJAX / _blank / download forms skipped
            const postForm = env.makeEl("form", { method: "POST", attrs: { method: "POST", action: "/accounts/login/" } });
            (env.docListeners.submit || []).forEach((fn) => fn({ defaultPrevented: false, target: postForm }));
            out.postFormTriggersFavicon = env.currentFaviconHref().startsWith("data:image/png;base64,FRAME_");

            // 8. pageshow (bfcache restore) resets ALL sources (nav + manual + active fetch)
            env.win.setTabLoading(true);
            env.win.beginTabLoading();
            (env.winListeners.pageshow || []).forEach((fn) => fn({ persisted: true }));
            out.pageshowResetsAll = env.currentFaviconHref() === "/static/img/IMG_5557.PNG";

            // Skipped forms: AJAX defaultPrevented, target="_blank", file download (.csv)
            const ajaxForm = env.makeEl("form", { method: "POST", attrs: { method: "POST", action: "/accounts/login/" } });
            (env.docListeners.submit || []).forEach((fn) => fn({ defaultPrevented: true, target: ajaxForm }));
            const blankForm = env.makeEl("form", { method: "POST", target: "_blank", attrs: { method: "POST", action: "/accounts/login/" } });
            (env.docListeners.submit || []).forEach((fn) => fn({ defaultPrevented: false, target: blankForm }));
            const dlForm = env.makeEl("form", { method: "GET", attrs: { method: "GET", action: "/my-uploads/facts/sheet.csv" } });
            (env.docListeners.submit || []).forEach((fn) => fn({ defaultPrevented: false, target: dlForm }));
            out.skippedFormsStayStatic = env.currentFaviconHref() === "/static/img/IMG_5557.PNG";

            // 9. hidePageLoading does NOT kill active beginTabLoading / fetch
            env.win.beginTabLoading();
            env.win.showPageLoading(false);
            env.win.hidePageLoading();
            out.hideNavKeepsActiveNetworkSpinning = env.currentFaviconHref().startsWith("data:image/png;base64,FRAME_");
            env.win.endTabLoading();
            out.endNetworkRestores = env.currentFaviconHref() === "/static/img/IMG_5557.PNG";

            // 10. Safety ceiling timer stops forgotten setTabLoading(true)
            env.win.setTabLoading(true);
            out.forgottenStartsSpinning = env.currentFaviconHref().startsWith("data:image/png;base64,FRAME_");
            env.advance(61000);
            out.safetyCeilingRestores = env.currentFaviconHref() === "/static/img/IMG_5557.PNG";
          }

          // 11. prefers-reduced-motion: reduce keeps favicon static always
          {
            const env = runScenario({ reducedMotion: true, readyState: "complete" });
            env.win.setTabLoading(true);
            env.win.showPageLoading(true);
            const p = env.win.fetch("/taxonomy/tree-data/");
            env.advance(500);
            out.reducedMotionStaysStatic = env.currentFaviconHref() === "/static/img/IMG_5557.PNG";
            env.fetchResolvers[0].resolve({ ok: true });
            await p;
            await env.flushPromises();
          }

          // 12. Cross-origin favicon sets crossOrigin="anonymous", retries without CORS on error,
          //     and falls back cleanly to SVG spinner frames without throwing if PNG fails altogether
          {
            const env = runScenario({
              faviconHref: "https://cdn.example.net/static/img/IMG_5557.PNG",
              imageBehavior: "fail-always",
              readyState: "complete",
            });
            out.crossOriginInitialAttr = env.imageAttempts[0].crossOrigin === "anonymous";
            env.win.setTabLoading(true);
            env.advance(50);
            out.crossOriginRetriedWithoutCors =
              env.imageAttempts.length >= 2 && env.imageAttempts[1].crossOrigin === null;
            out.fallbackSvgActive = env.currentFaviconHref().startsWith("data:image/svg+xml,");
            env.win.setTabLoading(false);
            out.fallbackRestoresOriginal =
              env.currentFaviconHref() === "https://cdn.example.net/static/img/IMG_5557.PNG";
          }

          // 13. Transient PNG failure recovers cleanly on subsequent load instead of stalling permanently
          {
            const env = runScenario({ imageBehavior: "fail-once", readyState: "loading" });
            env.advance(10); // first attempt fails -> fallback built, not permanently stalled
            env.win.setTabLoading(true);
            env.advance(20); // retry succeeds -> real PNG frames built and spinning!
            out.transientFailureRecoversToPng = env.currentFaviconHref().startsWith("data:image/png;base64,FRAME_");
            env.win.setTabLoading(false);
          }

          process.stdout.write(JSON.stringify(out));
          process.exit(0);
        }

        main().catch((err) => {
          console.error(err);
          process.exit(1);
        });
        """

        res = subprocess.run([node, "-e", probe, str(js_path)], check=True, capture_output=True, text=True)
        data = json.loads(res.stdout)
        expected = {
            "prebakeStartedAtInit": True,
            "sameOriginCrossOrigin": True,
            "beforeGraceHref": "/static/img/IMG_5557.PNG",
            "duringBothFetchesSpinning": True,
            "stillSpinningAfterFirstFinishes": True,
            "restoredAfterAllFetches": True,
            "fastFetchNoFlicker": True,
            "silentRequestsStayStatic": True,
            "xhrSpins": True,
            "xhrRestores": True,
            "silentXhrStatic": True,
            "regularLinkImmediateFavicon": True,
            "hidePageLoadingRestores": True,
            "postFormTriggersFavicon": True,
            "pageshowResetsAll": True,
            "skippedFormsStayStatic": True,
            "hideNavKeepsActiveNetworkSpinning": True,
            "endNetworkRestores": True,
            "forgottenStartsSpinning": True,
            "safetyCeilingRestores": True,
            "reducedMotionStaysStatic": True,
            "crossOriginInitialAttr": True,
            "crossOriginRetriedWithoutCors": True,
            "fallbackSvgActive": True,
            "fallbackRestoresOriginal": True,
            "transientFailureRecoversToPng": True,
        }
        self.assertEqual(data, expected)
