/* Snappy site-wide navigation & sliding tab selection:
   1. Sliding white pill indicator for every .tab-segmented-group (responsive across desktop/mobile + bfcache).
   2. Zero-delay navigation on tab click, storing the previous pill bounds in sessionStorage so the incoming page
      animates smoothly on arrival without adding click latency or double-click races.
   3. Instant visual active feedback on click (including #sidenav-footer) + subtle top progress hairline for slower
      page transitions. No hover document prefetching, so dynamic authenticated routes are never triggered early. */
(function () {
  "use strict";

  const STORAGE_KEY = "bag:tab-slide";
  const FRESH_MS = 3000;
  const PROGRESS_GRACE_MS = 40;
  const SPINNER_GRACE_MS = 100;
  const LOADING_SAFETY_MS = 15000;
  const FAVICON_SIZE = 64;
  const FAVICON_FRAME_COUNT = 12;
  const FAVICON_FPS_MS = 160;
  const SKIP_NAV = /(\.csv|\.zip|\/download|\/logout|\/delete|\/decide|\/open\/|\?edit=)/i;

  let progressTimer = null;
  let spinnerTimer = null;
  let safetyTimer = null;
  let isLoading = false;

  // Spinning beetle browser-tab favicon (progressive enhancement; respects prefers-reduced-motion).
  // Pre-bakes 12 crisp 64x64 rotated PNG frames once and replaces <link rel="icon"> in <head> each tick
  // so Microsoft Edge, Chrome, and Firefox all repaint the tab icon reliably during AJAX/in-page loading.
  let faviconOriginalHref = null;
  let faviconImage = null;
  let faviconFrames = [];
  let faviconTimer = null;
  let faviconFrameIdx = 0;
  let faviconActive = false;

  const reducedMotion = () =>
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function getFaviconLink() {
    return document.getElementById("site-favicon") || document.querySelector('link[rel~="icon"]');
  }

  function captureOriginalFavicon() {
    if (faviconOriginalHref !== null) return faviconOriginalHref;
    const link = getFaviconLink();
    faviconOriginalHref = (link && (link.getAttribute("href") || link.href)) || "/static/img/IMG_5557.PNG";
    return faviconOriginalHref;
  }

  function replaceFaviconHref(href) {
    if (!href || !document.head) return;
    document.head.querySelectorAll('link[rel~="icon"]').forEach((node) => {
      if (node.parentNode) node.parentNode.removeChild(node);
    });
    const fresh = document.createElement("link");
    fresh.id = "site-favicon";
    fresh.rel = "icon";
    fresh.type = "image/png";
    fresh.href = href;
    document.head.appendChild(fresh);
  }

  function buildFaviconFrames(img) {
    if (!img || !img.complete || !img.naturalWidth || !img.naturalHeight) return false;
    try {
      const sprite = document.createElement("canvas");
      sprite.width = FAVICON_SIZE;
      sprite.height = FAVICON_SIZE;
      const sctx = sprite.getContext("2d");
      if (!sctx) return false;
      const iw = img.naturalWidth;
      const ih = img.naturalHeight;
      const scale = Math.min((FAVICON_SIZE - 6) / iw, (FAVICON_SIZE - 6) / ih);
      const dw = iw * scale;
      const dh = ih * scale;
      sctx.drawImage(img, (FAVICON_SIZE - dw) / 2, (FAVICON_SIZE - dh) / 2, dw, dh);

      const frameCanvas = document.createElement("canvas");
      frameCanvas.width = FAVICON_SIZE;
      frameCanvas.height = FAVICON_SIZE;
      const fctx = frameCanvas.getContext("2d");
      if (!fctx) return false;

      const frames = [];
      for (let i = 0; i < FAVICON_FRAME_COUNT; i++) {
        fctx.clearRect(0, 0, FAVICON_SIZE, FAVICON_SIZE);
        fctx.save();
        fctx.translate(FAVICON_SIZE / 2, FAVICON_SIZE / 2);
        fctx.rotate((i * Math.PI * 2) / FAVICON_FRAME_COUNT);
        fctx.drawImage(sprite, -FAVICON_SIZE / 2, -FAVICON_SIZE / 2);
        fctx.restore();
        frames.push(frameCanvas.toDataURL("image/png"));
      }
      faviconFrames = frames;
      return true;
    } catch (_) {
      faviconFrames = [];
      return false;
    }
  }

  function stepFaviconFrame() {
    if (!faviconActive || !faviconFrames.length) return;
    replaceFaviconHref(faviconFrames[faviconFrameIdx]);
    faviconFrameIdx = (faviconFrameIdx + 1) % faviconFrames.length;
  }

  function startFaviconLoop() {
    if (!faviconActive || !faviconFrames.length || faviconTimer) return;
    stepFaviconFrame();
    faviconTimer = setInterval(stepFaviconFrame, FAVICON_FPS_MS);
  }

  function ensureFaviconFrames(onReady) {
    if (faviconFrames.length) {
      if (onReady) onReady();
      return;
    }
    const src = captureOriginalFavicon();
    const existing = document.getElementById("image_browser-icon");
    if (existing && existing.complete && existing.naturalWidth && buildFaviconFrames(existing)) {
      if (onReady) onReady();
      return;
    }
    if (faviconImage) {
      if (faviconImage.complete && faviconImage.naturalWidth && buildFaviconFrames(faviconImage)) {
        if (onReady) onReady();
      }
      return;
    }
    let retriedWithoutCors = false;
    const img = new Image();
    img.crossOrigin = "anonymous";
    img.onload = () => {
      if (buildFaviconFrames(img)) {
        if (onReady) onReady();
        if (faviconActive) startFaviconLoop();
      }
    };
    img.onerror = () => {
      if (!retriedWithoutCors) {
        retriedWithoutCors = true;
        img.removeAttribute("crossorigin");
        img.crossOrigin = null;
        img.src = src;
      }
    };
    img.src = src;
    faviconImage = img;
  }

  function setTabLoading(on) {
    if (!getFaviconLink() && !faviconOriginalHref) return;
    captureOriginalFavicon();
    if (!on) {
      faviconActive = false;
      if (faviconTimer) {
        clearInterval(faviconTimer);
        faviconTimer = null;
      }
      faviconFrameIdx = 0;
      if (faviconOriginalHref) {
        replaceFaviconHref(faviconOriginalHref);
      }
      return;
    }
    if (reducedMotion() || faviconActive) return;
    faviconActive = true;
    ensureFaviconFrames(startFaviconLoop);
  }

  window.setTabLoading = setTabLoading;

  function isNavigableUrl(href) {
    if (!href || href.startsWith("#") || href.startsWith("mailto:") || href.startsWith("tel:")) return null;
    try {
      const url = new URL(href, window.location.href);
      if (url.origin !== window.location.origin) return null;
      if (url.href === window.location.href) return null;
      if (url.pathname === window.location.pathname && url.search === window.location.search && url.hash) return null;
      if (SKIP_NAV.test(url.pathname + url.search)) return null;
      return url.href;
    } catch (_) {
      return null;
    }
  }

  function revealLoadingOverlay(immediate) {
    const overlay = document.getElementById("nav-loading-indicator");
    setTabLoading(true);
    if (!overlay) return;
    if (immediate) {
      overlay.classList.add("is-visible");
      overlay.hidden = false;
      return;
    }
    overlay.hidden = false;
    void overlay.offsetWidth;
    if (isLoading) overlay.classList.add("is-visible");
  }

  function showPageLoading(immediate) {
    const overlay = document.getElementById("nav-loading-indicator");
    const alreadyVisible = isLoading && overlay && !overlay.hidden && overlay.classList.contains("is-visible");
    isLoading = true;
    const bar = document.getElementById("nav-progress");
    if (progressTimer) {
      clearTimeout(progressTimer);
      progressTimer = null;
    }
    if (spinnerTimer) {
      clearTimeout(spinnerTimer);
      spinnerTimer = null;
    }
    if (safetyTimer) {
      clearTimeout(safetyTimer);
      safetyTimer = null;
    }
    if (immediate || alreadyVisible) {
      if (bar) bar.classList.add("is-loading");
      revealLoadingOverlay(true);
    } else {
      if (bar) {
        progressTimer = setTimeout(() => {
          progressTimer = null;
          if (isLoading) {
            bar.classList.add("is-loading");
            setTabLoading(true);
          }
        }, PROGRESS_GRACE_MS);
      }
      spinnerTimer = setTimeout(() => {
        spinnerTimer = null;
        if (isLoading) revealLoadingOverlay(false);
      }, SPINNER_GRACE_MS);
    }
    safetyTimer = setTimeout(hidePageLoading, LOADING_SAFETY_MS);
  }

  function hidePageLoading() {
    isLoading = false;
    if (progressTimer) {
      clearTimeout(progressTimer);
      progressTimer = null;
    }
    if (spinnerTimer) {
      clearTimeout(spinnerTimer);
      spinnerTimer = null;
    }
    if (safetyTimer) {
      clearTimeout(safetyTimer);
      safetyTimer = null;
    }
    setTabLoading(false);
    const bar = document.getElementById("nav-progress");
    if (bar) bar.classList.remove("is-loading");
    const overlay = document.getElementById("nav-loading-indicator");
    if (overlay) {
      overlay.classList.remove("is-visible");
      overlay.hidden = true;
    }
  }

  function startNavProgress() {
    showPageLoading(false);
  }

  function resetNavProgress() {
    hidePageLoading();
  }

  window.showPageLoading = showPageLoading;
  window.hidePageLoading = hidePageLoading;

  function isVisible(el) {
    return !!(el && (el.offsetWidth > 0 || el.offsetHeight > 0 || el.getClientRects().length > 0));
  }

  function groupKey(nav) {
    const ids = Array.from(nav.querySelectorAll(".tab-segment")).map((el) => {
      const testid = el.getAttribute("data-testid") || "";
      return (testid.replace(/^mobile-/, "") || el.textContent.trim());
    });
    return ids.join("|");
  }

  function place(slider, el, animate) {
    if (!slider || !el) return;
    if (el.offsetWidth === 0) {
      slider.style.opacity = "0";
      return;
    }
    if (!animate || reducedMotion()) {
      slider.classList.remove("is-animated");
    } else {
      slider.classList.add("is-animated");
    }
    slider.style.width = `${el.offsetWidth}px`;
    slider.style.transform = `translate3d(${el.offsetLeft}px, 0, 0)`;
    slider.style.opacity = "1";
  }

  function readSaved(expectedKey) {
    try {
      const raw = sessionStorage.getItem(STORAGE_KEY);
      if (!raw) return null;
      const data = JSON.parse(raw);
      if (!data || Date.now() - (data.ts || 0) > FRESH_MS) {
        sessionStorage.removeItem(STORAGE_KEY);
        return null;
      }
      if (expectedKey && data.group !== expectedKey) return null;
      sessionStorage.removeItem(STORAGE_KEY);
      return data;
    } catch (_) {
      return null;
    }
  }

  function writeSaved(payload) {
    try {
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
    } catch (_) {
      // sessionStorage may be unavailable in private browsing modes
    }
  }

  function activeSegment(nav) {
    return (
      nav.querySelector('.tab-segment[aria-current="page"]') ||
      nav.querySelector(".tab-segment.tab-segment-active")
    );
  }

  function setVisualActive(nav, target) {
    nav.querySelectorAll(".tab-segment").forEach((el) => {
      const on = el === target;
      el.classList.toggle("tab-segment-active", on);
      el.classList.toggle("tab-segment-inactive", !on);
    });
  }

  function scrollActiveIntoView(nav, active) {
    if (!isVisible(nav)) return;
    const scroller = nav.closest(".page-tabs-scroll");
    if (!scroller || !active || scroller.scrollWidth <= scroller.clientWidth) return;
    const left = active.offsetLeft;
    const right = left + active.offsetWidth;
    if (left < scroller.scrollLeft || right > scroller.scrollLeft + scroller.clientWidth) {
      active.scrollIntoView({ inline: "nearest", block: "nearest", behavior: "auto" });
    }
  }

  function initNav(nav) {
    if (!nav || nav.dataset.sliderInit === "1") return;
    const segments = Array.from(nav.querySelectorAll(".tab-segment"));
    if (segments.length < 2) return;

    nav.dataset.sliderInit = "1";
    const key = groupKey(nav);
    const slider = document.createElement("span");
    slider.className = "tab-slider";
    slider.setAttribute("aria-hidden", "true");
    slider.style.opacity = "0";
    nav.insertBefore(slider, nav.firstChild);
    nav.classList.add("has-slider");

    const hasLinks = segments.some((el) => el.tagName === "A" && el.hasAttribute("href"));
    let current = activeSegment(nav);

    const placeCurrent = (animate) => {
      if (current) {
        place(slider, current, animate);
      } else {
        slider.style.opacity = "0";
      }
    };

    const syncNow = () => {
      const cur = hasLinks ? nav.querySelector('.tab-segment[aria-current="page"]') : activeSegment(nav);
      current = cur;
      setVisualActive(nav, cur);
      if (cur) {
        place(slider, cur, false);
        scrollActiveIntoView(nav, cur);
      } else {
        slider.style.opacity = "0";
      }
    };

    const visible = isVisible(nav);
    const saved = visible ? readSaved(key) : null;
    if (!current) {
      setVisualActive(nav, null);
      slider.style.opacity = "0";
      requestAnimationFrame(() => slider.classList.add("is-animated"));
    } else if (saved && !saved.done && !reducedMotion() && typeof saved.fromLeft === "number") {
      slider.classList.remove("is-animated");
      slider.style.width = `${saved.fromWidth}px`;
      slider.style.transform = `translate3d(${saved.fromLeft}px, 0, 0)`;
      slider.style.opacity = "1";
      void slider.offsetWidth;
      requestAnimationFrame(() => placeCurrent(true));
    } else if (visible) {
      placeCurrent(false);
      requestAnimationFrame(() => slider.classList.add("is-animated"));
    }
    if (current) {
      scrollActiveIntoView(nav, current);
    }

    segments.forEach((seg) => {
      seg.addEventListener("click", (event) => {
        if (
          event.defaultPrevented ||
          event.button !== 0 ||
          event.metaKey ||
          event.ctrlKey ||
          event.shiftKey ||
          event.altKey
        ) {
          return;
        }
        const isLink = seg.tagName === "A" && seg.hasAttribute("href");
        if (isLink && (seg.target === "_blank" || seg.hasAttribute("download"))) {
          return;
        }
        if (seg === current) {
          return;
        }

        const hadCurrent = !!current;
        const fromLeft = current ? current.offsetLeft : seg.offsetLeft;
        const fromWidth = current ? current.offsetWidth : seg.offsetWidth;
        current = seg;
        setVisualActive(nav, seg);
        place(slider, seg, hadCurrent);
        scrollActiveIntoView(nav, seg);

        if (isLink) {
          const href = seg.getAttribute("href");
          if (!isNavigableUrl(href)) return;
          if (!reducedMotion()) {
            writeSaved({ group: key, fromLeft, fromWidth, done: false, ts: Date.now() });
          }
          showPageLoading(true);
        }
      });
    });

    if ("ResizeObserver" in window) {
      new ResizeObserver(() => placeCurrent(false)).observe(nav);
    }
    window.addEventListener("resize", () => placeCurrent(false));
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(() => placeCurrent(false));
    }
    window.addEventListener("pageshow", () => {
      resetNavProgress();
      syncNow();
      requestAnimationFrame(() => slider.classList.add("is-animated"));
    });
  }

  function initNavigationFeedback() {
    document.addEventListener("click", (event) => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
        return;
      }
      const a = event.target && event.target.closest ? event.target.closest("a[href]") : null;
      if (!a || a.target === "_blank" || a.hasAttribute("download")) return;
      const url = isNavigableUrl(a.getAttribute("href"));
      if (!url) return;

      // Instant active highlight for desktop rail (including #sidenav-footer) and mobile menu links
      const navContainer = a.closest("#sidenav, #mobile-menu");
      if (navContainer && a.id !== "sidenav-logo") {
        navContainer.querySelectorAll("a[href]").forEach((el) => {
          el.classList.remove("bg-gray-200", "font-semibold");
        });
        a.classList.add("bg-gray-200", "font-semibold");
      }
      if (a.classList.contains("tab-segment") || navContainer) {
        showPageLoading(true);
      } else {
        startNavProgress();
      }
    });

    // Show loading feedback on standard GET filter/search forms (skip AJAX forms and downloads)
    document.addEventListener("submit", (event) => {
      const form = event.target;
      if (!form || event.defaultPrevented) return;
      if (form.hasAttribute("data-kg-form") || form.hasAttribute("data-kg-group-open") || form.hasAttribute("data-fg")) return;
      if ((form.method || "get").toLowerCase() !== "get") return;
      if (form.target === "_blank") return;
      startNavProgress();
    });

    window.addEventListener("pageshow", resetNavProgress);
  }

  function initAll() {
    document.querySelectorAll(".tab-segmented-group").forEach(initNav);
  }

  function warmFaviconFrames() {
    if (!reducedMotion()) {
      ensureFaviconFrames();
    }
  }

  window.initSlidingTabs = initAll;
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      initAll();
      initNavigationFeedback();
    });
  } else {
    initAll();
    initNavigationFeedback();
  }
  if (document.readyState === "complete") {
    warmFaviconFrames();
  } else {
    window.addEventListener("load", warmFaviconFrames, { once: true });
  }
})();
