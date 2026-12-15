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
  const PROGRESS_GRACE_MS = 120;
  const SPINNER_GRACE_MS = 240;
  const LOADING_SAFETY_MS = 15000;
  const FAVICON_SIZE = 32;
  const FAVICON_FPS_MS = 100;
  const SKIP_NAV = /(\.csv|\.zip|\/download|\/logout|\/delete|\/decide|\/open\/|\?edit=)/i;

  let progressTimer = null;
  let spinnerTimer = null;
  let safetyTimer = null;

  // Spinning beetle browser-tab favicon (progressive enhancement; respects prefers-reduced-motion)
  let faviconOriginalHref = null;
  let faviconImage = null;
  let faviconCanvas = null;
  let faviconTimer = null;
  let faviconAngle = 0;
  let faviconActive = false;

  const reducedMotion = () =>
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function getFaviconLink() {
    return document.getElementById("site-favicon") || document.querySelector('link[rel~="icon"]');
  }

  function drawFaviconFrame() {
    const link = getFaviconLink();
    if (!link || !faviconImage || !faviconImage.complete || !faviconImage.naturalWidth) return;
    try {
      if (!faviconCanvas) {
        faviconCanvas = document.createElement("canvas");
        faviconCanvas.width = FAVICON_SIZE;
        faviconCanvas.height = FAVICON_SIZE;
      }
      const ctx = faviconCanvas.getContext("2d");
      if (!ctx) return;
      ctx.clearRect(0, 0, FAVICON_SIZE, FAVICON_SIZE);
      ctx.save();
      ctx.translate(FAVICON_SIZE / 2, FAVICON_SIZE / 2);
      ctx.rotate(faviconAngle);
      const iw = faviconImage.naturalWidth;
      const ih = faviconImage.naturalHeight;
      const scale = Math.min((FAVICON_SIZE - 4) / iw, (FAVICON_SIZE - 4) / ih);
      const dw = iw * scale;
      const dh = ih * scale;
      ctx.drawImage(faviconImage, -dw / 2, -dh / 2, dw, dh);
      ctx.restore();
      link.href = faviconCanvas.toDataURL("image/png");
      faviconAngle = (faviconAngle + Math.PI / 5) % (Math.PI * 2);
    } catch (_) {
      setTabLoading(false);
    }
  }

  function setTabLoading(on) {
    const link = getFaviconLink();
    if (!link) return;
    if (faviconOriginalHref === null) {
      faviconOriginalHref = link.getAttribute("href") || link.href || "/static/img/IMG_5557.PNG";
    }
    if (!on) {
      faviconActive = false;
      if (faviconTimer) {
        clearInterval(faviconTimer);
        faviconTimer = null;
      }
      faviconAngle = 0;
      if (faviconOriginalHref) {
        link.href = faviconOriginalHref;
      }
      return;
    }
    if (reducedMotion() || faviconActive) return;
    faviconActive = true;
    if (!faviconImage) {
      const img = new Image();
      img.onload = () => {
        if (faviconActive) drawFaviconFrame();
      };
      img.src = faviconOriginalHref;
      faviconImage = img;
    }
    if (faviconImage.complete && faviconImage.naturalWidth) {
      drawFaviconFrame();
    }
    faviconTimer = setInterval(drawFaviconFrame, FAVICON_FPS_MS);
  }

  window.setTabLoading = setTabLoading;

  function isNavigableUrl(href) {
    if (!href || href.startsWith("#") || href.startsWith("mailto:") || href.startsWith("tel:")) return null;
    try {
      const url = new URL(href, window.location.href);
      if (url.origin !== window.location.origin) return null;
      if (url.href === window.location.href) return null;
      if (SKIP_NAV.test(url.pathname + url.search)) return null;
      return url.href;
    } catch (_) {
      return null;
    }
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
        setTabLoading(true);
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
    setTabLoading(false);
    const bar = document.getElementById("nav-progress");
    if (bar) bar.classList.remove("is-loading");
    const pill = document.getElementById("nav-loading-indicator");
    if (pill) {
      pill.classList.remove("is-visible");
      pill.hidden = true;
    }
  }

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

    let current = activeSegment(nav) || segments[0];

    const syncNow = () => {
      const cur = activeSegment(nav) || current;
      if (cur) {
        current = cur;
        setVisualActive(nav, cur);
        place(slider, cur, false);
        scrollActiveIntoView(nav, cur);
      }
    };

    const visible = isVisible(nav);
    const saved = visible ? readSaved(key) : null;
    if (saved && !saved.done && !reducedMotion() && typeof saved.fromLeft === "number") {
      slider.classList.remove("is-animated");
      slider.style.width = `${saved.fromWidth}px`;
      slider.style.transform = `translate3d(${saved.fromLeft}px, 0, 0)`;
      slider.style.opacity = "1";
      void slider.offsetWidth;
      requestAnimationFrame(() => place(slider, current, true));
    } else if (visible) {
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
          if (!reducedMotion()) {
            writeSaved({ group: key, fromLeft, fromWidth, done: false, ts: Date.now() });
          }
          startNavProgress();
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
      initNavigationFeedback();
    });
  } else {
    initAll();
    initNavigationFeedback();
  }
})();
