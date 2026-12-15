/* Sliding selection indicator for .tab-segmented-group (page_tabs.html and any segmented tab bar).
   Keeps the active pill responsive on click, resizes cleanly across desktop/mobile viewports, and
   handles browser back/forward (bfcache) without stale selection state. */
(function () {
  "use strict";

  const STORAGE_KEY = "bag:tab-slide";
  const SLIDE_NAV_DELAY_MS = 185;
  const FRESH_MS = 3000;
  const reducedMotion = () =>
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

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
      syncNow();
      requestAnimationFrame(() => slider.classList.add("is-animated"));
    });
  }

  function initAll() {
    document.querySelectorAll(".tab-segmented-group").forEach(initNav);
  }

  window.initSlidingTabs = initAll;
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initAll);
  } else {
    initAll();
  }
})();

