/* Snappy site-wide navigation & sliding tab selection:
   1. Sliding white pill indicator for every .tab-segmented-group (responsive across desktop/mobile + bfcache).
   2. Smart same-origin GET link prefetch on pointerenter/pointerdown/focusin for nav rails, tabs, and home cards.
   3. Instant visual active feedback on click + subtle top progress hairline for slower page transitions. */
(function () {
  "use strict";

  const STORAGE_KEY = "bag:tab-slide";
  const SLIDE_NAV_DELAY_MS = 135;
  const FRESH_MS = 3000;
  const PROGRESS_GRACE_MS = 120;
  const SPINNER_GRACE_MS = 240;
  const LOADING_SAFETY_MS = 15000;
  const MAX_PREFETCH = 24;
  const SKIP_PREFETCH = /(\.csv|\.zip|\/download|\/logout|\/delete|\/decide|\/open\/|\?edit=)/i;

  const prefetched = new Set();
  let progressTimer = null;
  let spinnerTimer = null;
  let safetyTimer = null;

  const reducedMotion = () =>
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function canPrefetchUrl(href) {
    if (!href || href.startsWith("#") || href.startsWith("mailto:") || href.startsWith("tel:")) return null;
    if (navigator.connection && navigator.connection.saveData) return null;
    try {
      const url = new URL(href, window.location.href);
      if (url.origin !== window.location.origin) return null;
      if (url.href === window.location.href) return null;
      if (SKIP_PREFETCH.test(url.pathname + url.search)) return null;
      return url.href;
    } catch (_) {
      return null;
    }
  }

  function prefetchLink(anchor) {
    if (!anchor || anchor.tagName !== "A" || anchor.target === "_blank" || anchor.hasAttribute("download")) return;
    if (prefetched.size >= MAX_PREFETCH) return;
    const url = canPrefetchUrl(anchor.getAttribute("href"));
    if (!url || prefetched.has(url)) return;
    prefetched.add(url);
    const link = document.createElement("link");
    link.rel = "prefetch";
    link.as = "document";
    link.href = url;
    document.head.appendChild(link);
  }

  function startNavProgress() {
    const bar = document.getElementById("nav-progress");
    const pill = document.getElementById("nav-loading-indicator");
    if (progressTimer) clearTimeout(progressTimer);
    if (spinnerTimer) clearTimeout(spinnerTimer);
    if (safetyTimer) clearTimeout(safetyTimer);
    if (bar) {
      progressTimer = setTimeout(() => {
        progressTimer = null;
        bar.classList.add("is-loading");
      }, PROGRESS_GRACE_MS);
    }
    if (pill) {
      spinnerTimer = setTimeout(() => {
        spinnerTimer = null;
        pill.hidden = false;
        requestAnimationFrame(() => pill.classList.add("is-visible"));
      }, SPINNER_GRACE_MS);
    }
    safetyTimer = setTimeout(resetNavProgress, LOADING_SAFETY_MS);
  }

  function resetNavProgress() {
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
    const bar = document.getElementById("nav-progress");
    if (bar) bar.classList.remove("is-loading");
    const pill = document.getElementById("nav-loading-indicator");
    if (pill) {
      pill.classList.remove("is-visible");
      pill.hidden = true;
    }
  }

  function groupKey(nav) {
    const ids = Array.from(nav.querySelectorAll(".tab-segment")).map(
      (el) => el.getAttribute("data-testid") || el.textContent.trim()
    );
    return ids.join("|");
  }

  function place(slider, el, animate) {
    if (!slider || !el) return;
    if (!animate || reducedMotion()) {
      slider.classList.remove("is-animated");
    } else {
      slider.classList.add("is-animated");
    }
    slider.style.width = `${el.offsetWidth}px`;
    slider.style.transform = `translate3d(${el.offsetLeft}px, 0, 0)`;
    slider.style.opacity = "1";
  }

  function readSaved() {
    try {
      const raw = sessionStorage.getItem(STORAGE_KEY);
      if (!raw) return null;
      sessionStorage.removeItem(STORAGE_KEY);
      const data = JSON.parse(raw);
      if (!data || Date.now() - (data.ts || 0) > FRESH_MS) return null;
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

    let current = activeSegment(nav) || segments[0];
    let pendingTimer = null;

    const syncNow = () => {
      const cur = activeSegment(nav) || current;
      if (cur) {
        current = cur;
        setVisualActive(nav, cur);
        place(slider, cur, false);
        scrollActiveIntoView(nav, cur);
      }
    };

    const saved = readSaved();
    if (saved && saved.group === key && !saved.done && !reducedMotion() && typeof saved.fromLeft === "number") {
      slider.classList.remove("is-animated");
      slider.style.width = `${saved.fromWidth}px`;
      slider.style.transform = `translate3d(${saved.fromLeft}px, 0, 0)`;
      slider.style.opacity = "1";
      void slider.offsetWidth;
      requestAnimationFrame(() => place(slider, current, true));
    } else {
      place(slider, current, false);
      requestAnimationFrame(() => slider.classList.add("is-animated"));
    }
    scrollActiveIntoView(nav, current);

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

        const fromLeft = current ? current.offsetLeft : seg.offsetLeft;
        const fromWidth = current ? current.offsetWidth : seg.offsetWidth;
        current = seg;
        setVisualActive(nav, seg);
        place(slider, seg, true);
        scrollActiveIntoView(nav, seg);

        if (isLink) {
          const href = seg.getAttribute("href");
          if (!href || href.startsWith("#")) return;
          prefetchLink(seg);
          startNavProgress();
          if (reducedMotion()) {
            return;
          }
          event.preventDefault();
          if (pendingTimer) clearTimeout(pendingTimer);
          writeSaved({ group: key, fromLeft, fromWidth, done: true, ts: Date.now() });
          pendingTimer = setTimeout(() => {
            pendingTimer = null;
            window.location.assign(href);
          }, SLIDE_NAV_DELAY_MS);
        }
      });
    });

    if ("ResizeObserver" in window) {
      new ResizeObserver(() => place(slider, current, false)).observe(nav);
    }
    window.addEventListener("resize", () => place(slider, current, false));
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(() => place(slider, current, false));
    }
    window.addEventListener("pageshow", () => {
      if (pendingTimer) {
        clearTimeout(pendingTimer);
        pendingTimer = null;
      }
      resetNavProgress();
      syncNow();
      requestAnimationFrame(() => slider.classList.add("is-animated"));
    });
  }

  function initPrefetchAndFeedback() {
    const NAV_SELECTOR = [
      "#sidenav a[href]",
      "#mobile-menu a[href]",
      ".tab-segment[href]",
      '[data-testid^="home-section-"]',
      '[data-testid="lb-tabs"] a[href]',
      '[data-testid="periods"] a[href]',
      ".kg-lists a[href]",
    ].join(", ");

    const warm = (event) => {
      const a = event.target && event.target.closest ? event.target.closest(NAV_SELECTOR) : null;
      if (a) prefetchLink(a);
    };

    document.addEventListener("pointerenter", warm, true);
    document.addEventListener("pointerdown", warm, { capture: true, passive: true });
    document.addEventListener("focusin", warm, true);

    document.addEventListener("click", (event) => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
        return;
      }
      const a = event.target && event.target.closest ? event.target.closest("a[href]") : null;
      if (!a || a.target === "_blank" || a.hasAttribute("download")) return;
      const url = canPrefetchUrl(a.getAttribute("href"));
      if (!url) return;

      // Instant active highlight for desktop rail and mobile menu links
      const navContainer = a.closest("#sideItems, #mobile-menu");
      if (navContainer && a.id !== "sidenav-logo") {
        navContainer.querySelectorAll("a[href]").forEach((el) => {
          el.classList.remove("bg-gray-200", "font-semibold");
        });
        a.classList.add("bg-gray-200", "font-semibold");
      }
      startNavProgress();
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

  window.initSlidingTabs = initAll;
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      initAll();
      initPrefetchAndFeedback();
    });
  } else {
    initAll();
    initPrefetchAndFeedback();
  }
})();
