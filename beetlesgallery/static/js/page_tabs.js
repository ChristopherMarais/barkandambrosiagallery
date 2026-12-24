/* Snappy site-wide navigation, sliding tab selection, and spinning beetle tab favicon:
   1. Sliding white pill indicator for every .tab-segmented-group (responsive across desktop/mobile + bfcache).
   2. Zero-delay navigation on tab click, storing the previous pill bounds in sessionStorage so the incoming page
      animates smoothly on arrival without adding click latency or double-click races.
   3. Instant visual active feedback on click (including #sidenav-footer), navigable GET and non-AJAX POST form
      submissions, and automatic ref-counted tracking of same-origin fetch / XMLHttpRequest loads so the spinning
      beetle browser-tab favicon works reliably across the entire website without flickering or getting stuck. */
(function () {
  "use strict";

  const STORAGE_KEY = "bag:tab-slide";
  const FRESH_MS = 3000;
  const PROGRESS_GRACE_MS = 40;
  const SPINNER_GRACE_MS = 100;
  const LOADING_SAFETY_MS = 15000;
  const NETWORK_FAVICON_GRACE_MS = 80;
  const FAVICON_SAFETY_MS = 60000;
  const FAVICON_SIZE = 64;
  const FAVICON_FRAME_COUNT = 12;
  const FAVICON_FPS_MS = 160;
  const FAVICON_MAX_RETRIES = 2;
  const SKIP_NAV = /(\.(?:csv|zip|xlsx|xls|tsv|pdf|json|txt|log)(?:$|[?#])|\/download(?:\/|$|\?)|\/reference\/download|\/interactions\/download\/|\/export\.(?:csv|json)|[?&]download=1(?:&|$))/i;
  const SILENT_NETWORK_URL = /(?:\/upcoming(?:\/|$|\?)|\/prepare(?:\/|$|\?)|\/preload(?:\/|$|\?)|\/images\/[^/]+\/(?:preview|card)(?:\/|$|\?)|\/crop\/|\/warm(?:\/|$|\?)|\/heartbeat(?:\/|$|\?)|\/events\/(?:$|\?)|favicon|manifest|\.(?:png|jpe?g|webp|gif|svg|ico|woff2?|ttf|eot|css|js|map)(?:$|[?#]))/i;

  let progressTimer = null;
  let spinnerTimer = null;
  let safetyTimer = null;
  let isLoading = false;

  // Spinning beetle browser-tab favicon (progressive enhancement; respects prefers-reduced-motion).
  // Pre-bakes 12 crisp 64x64 rotated PNG frames immediately at script init and replaces <link rel="icon"> in <head>
  // each tick so Microsoft Edge, Chrome, and Firefox all repaint the tab icon reliably during page and AJAX loads.
  let faviconOriginalHref = null;
  let faviconImage = null;
  let faviconLoading = false;
  let faviconRetryCount = 0;
  let faviconFrames = [];
  let faviconFallbackFrames = [];
  let faviconReadyCallbacks = [];
  let faviconTimer = null;
  let faviconSafetyTimer = null;
  let faviconFrameIdx = 0;
  let faviconActive = false;
  let faviconDirty = false;

  // Clean reference-counted loading sources so overlapping requests never cancel each other early.
  let manualTabLoading = false;
  let pageNavLoading = false;
  let activeNetworkLoads = 0;
  let loadGeneration = 0;
  const pendingAutoTimers = new Set();
  let navFeedbackInit = false;

  const reducedMotion = () =>
    Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

  function getFaviconLink() {
    return document.getElementById("site-favicon") || document.querySelector('link[rel~="icon"]');
  }

  function captureOriginalFavicon() {
    if (faviconOriginalHref !== null) return faviconOriginalHref;
    const link = getFaviconLink();
    const href = link && (link.getAttribute("href") || link.href);
    if (href && !href.startsWith("data:")) {
      faviconOriginalHref = href;
    } else if (link) {
      faviconOriginalHref = "/static/img/IMG_5557.PNG";
    }
    return faviconOriginalHref;
  }

  function isCrossOriginUrl(src) {
    try {
      return new URL(src, window.location.href).origin !== window.location.origin;
    } catch (_) {
      return false;
    }
  }

  function replaceFaviconHref(href) {
    if (!href || !document.head) return;
    document.head.querySelectorAll('link[rel~="icon"]').forEach((node) => {
      if (node.parentNode) node.parentNode.removeChild(node);
    });
    const fresh = document.createElement("link");
    fresh.id = "site-favicon";
    fresh.rel = "icon";
    fresh.type = href.startsWith("data:image/svg+xml") ? "image/svg+xml" : "image/png";
    fresh.href = href;
    if (typeof fresh.setAttribute === "function") {
      fresh.setAttribute("rel", "icon");
      fresh.setAttribute("type", fresh.type);
      fresh.setAttribute("href", href);
    }
    document.head.appendChild(fresh);
  }

  function activeFaviconFrames() {
    return faviconFrames.length ? faviconFrames : faviconFallbackFrames;
  }

  function buildFallbackFaviconFrames() {
    if (faviconFallbackFrames.length) return true;
    const frames = [];
    for (let i = 0; i < FAVICON_FRAME_COUNT; i++) {
      const deg = Math.round((i * 360) / FAVICON_FRAME_COUNT);
      const svg =
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">' +
        '<circle cx="32" cy="32" r="22" fill="none" stroke="#d1d5db" stroke-width="6"/>' +
        '<path d="M32 10 A22 22 0 0 1 54 32" fill="none" stroke="#1f2937" stroke-width="6" stroke-linecap="round"' +
        ' transform="rotate(' + deg + ' 32 32)"/>' +
        "</svg>";
      frames.push("data:image/svg+xml," + encodeURIComponent(svg));
    }
    faviconFallbackFrames = frames;
    return true;
  }

  function buildFaviconFrames(img) {
    if (!img || !img.complete || !img.naturalWidth || !img.naturalHeight) return false;
    try {
      const sprite = document.createElement("canvas");
      if (!sprite || typeof sprite.getContext !== "function") return false;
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
      if (!frameCanvas || typeof frameCanvas.getContext !== "function") return false;
      frameCanvas.width = FAVICON_SIZE;
      frameCanvas.height = FAVICON_SIZE;
      const fctx = frameCanvas.getContext("2d");
      if (!fctx || typeof frameCanvas.toDataURL !== "function") return false;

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

  function flushFaviconReadyCallbacks() {
    const queue = faviconReadyCallbacks.slice();
    faviconReadyCallbacks = [];
    queue.forEach((cb) => {
      try {
        cb();
      } catch (_) {
        // never break other callers if a callback throws
      }
    });
  }

  function stepFaviconFrame() {
    const frames = activeFaviconFrames();
    if (!faviconActive || !frames.length) return;
    faviconDirty = true;
    replaceFaviconHref(frames[faviconFrameIdx % frames.length]);
    faviconFrameIdx = (faviconFrameIdx + 1) % frames.length;
  }

  function startFaviconLoop() {
    const frames = activeFaviconFrames();
    if (!faviconActive || !frames.length || faviconTimer) return;
    stepFaviconFrame();
    faviconTimer = setInterval(stepFaviconFrame, FAVICON_FPS_MS);
  }

  function stopFaviconLoop() {
    faviconActive = false;
    if (faviconTimer) {
      clearInterval(faviconTimer);
      faviconTimer = null;
    }
    if (faviconSafetyTimer) {
      clearTimeout(faviconSafetyTimer);
      faviconSafetyTimer = null;
    }
    faviconFrameIdx = 0;
    if (faviconDirty && faviconOriginalHref) {
      faviconDirty = false;
      replaceFaviconHref(faviconOriginalHref);
    }
  }

  function ensureFaviconFrames(onReady) {
    if (faviconFrames.length) {
      if (onReady) onReady();
      return;
    }
    const src = captureOriginalFavicon();
    if (!src) return;

    const existing = document.getElementById("image_browser-icon");
    if (existing && existing.complete && existing.naturalWidth && buildFaviconFrames(existing)) {
      if (onReady) onReady();
      flushFaviconReadyCallbacks();
      if (faviconActive) startFaviconLoop();
      return;
    }

    if (onReady && faviconReadyCallbacks.indexOf(onReady) === -1) {
      faviconReadyCallbacks.push(onReady);
    }

    if (faviconLoading) {
      if (faviconImage && faviconImage.complete && faviconImage.naturalWidth && buildFaviconFrames(faviconImage)) {
        faviconLoading = false;
        flushFaviconReadyCallbacks();
        if (faviconActive) startFaviconLoop();
      }
      return;
    }

    if (faviconRetryCount >= FAVICON_MAX_RETRIES) {
      buildFallbackFaviconFrames();
      flushFaviconReadyCallbacks();
      if (faviconActive) startFaviconLoop();
      return;
    }

    if (typeof Image !== "function") {
      buildFallbackFaviconFrames();
      flushFaviconReadyCallbacks();
      if (faviconActive) startFaviconLoop();
      return;
    }

    const crossOrigin = isCrossOriginUrl(src);
    let retriedWithoutCors = false;
    const img = new Image();
    faviconLoading = true;
    faviconImage = img;
    if (crossOrigin) {
      img.crossOrigin = "anonymous";
    }

    const finishWithFallback = () => {
      faviconLoading = false;
      faviconImage = null;
      faviconRetryCount += 1;
      buildFallbackFaviconFrames();
      flushFaviconReadyCallbacks();
      if (faviconActive) startFaviconLoop();
    };

    img.onload = () => {
      faviconLoading = false;
      if (buildFaviconFrames(img)) {
        flushFaviconReadyCallbacks();
        if (faviconActive) startFaviconLoop();
      } else {
        finishWithFallback();
      }
    };

    img.onerror = () => {
      if (crossOrigin && !retriedWithoutCors) {
        retriedWithoutCors = true;
        if (typeof img.removeAttribute === "function") img.removeAttribute("crossorigin");
        img.crossOrigin = null;
        img.src = src;
        return;
      }
      finishWithFallback();
    };

    img.src = src;
  }

  function shouldSpinFavicon() {
    return Boolean(manualTabLoading || pageNavLoading || activeNetworkLoads > 0);
  }

  function armFaviconSafety() {
    if (faviconSafetyTimer) {
      clearTimeout(faviconSafetyTimer);
      faviconSafetyTimer = null;
    }
    faviconSafetyTimer = setTimeout(() => {
      faviconSafetyTimer = null;
      resetAllTabLoading();
    }, FAVICON_SAFETY_MS);
  }

  function syncFaviconState(refreshSafety) {
    if (!getFaviconLink() && !faviconOriginalHref) return;
    captureOriginalFavicon();
    if (!shouldSpinFavicon() || reducedMotion()) {
      stopFaviconLoop();
      return;
    }
    if (refreshSafety || !faviconSafetyTimer) {
      armFaviconSafety();
    }
    if (faviconActive) {
      if (!faviconTimer && activeFaviconFrames().length) {
        startFaviconLoop();
      }
      return;
    }
    faviconActive = true;
    ensureFaviconFrames(startFaviconLoop);
  }

  function clearPendingAutoTimers() {
    pendingAutoTimers.forEach((timer) => clearTimeout(timer));
    pendingAutoTimers.clear();
  }

  function resetAllTabLoading() {
    loadGeneration += 1;
    clearPendingAutoTimers();
    manualTabLoading = false;
    pageNavLoading = false;
    activeNetworkLoads = 0;
    syncFaviconState(false);
  }

  function setTabLoading(on) {
    manualTabLoading = Boolean(on);
    syncFaviconState(manualTabLoading);
  }

  function beginTabLoading() {
    activeNetworkLoads += 1;
    syncFaviconState(true);
  }

  function endTabLoading() {
    if (activeNetworkLoads > 0) activeNetworkLoads -= 1;
    syncFaviconState(false);
  }

  window.setTabLoading = setTabLoading;
  window.beginTabLoading = beginTabLoading;
  window.endTabLoading = endTabLoading;

  // ---------- Automatic site-wide fetch & XMLHttpRequest activity tracker ----------
  function isSilentHeaderValue(val) {
    if (val === undefined || val === null) return false;
    const norm = String(val).trim().toLowerCase();
    return norm !== "" && norm !== "0" && norm !== "false";
  }

  function isSilentHeaderEntry(name, value) {
    if (!name) return false;
    const key = String(name).trim().toLowerCase();
    if (key !== "x-silent-loading" && key !== "x-background-prefetch") return false;
    return isSilentHeaderValue(value);
  }

  function hasSilentHeader(headers) {
    if (!headers) return false;
    if (typeof headers.get === "function") {
      return (
        isSilentHeaderValue(headers.get("X-Silent-Loading")) ||
        isSilentHeaderValue(headers.get("X-Background-Prefetch"))
      );
    }
    if (Array.isArray(headers)) {
      return headers.some((pair) => Array.isArray(pair) && isSilentHeaderEntry(pair[0], pair[1]));
    }
    if (typeof headers === "object") {
      const keys = Object.keys(headers);
      for (let i = 0; i < keys.length; i++) {
        if (isSilentHeaderEntry(keys[i], headers[keys[i]])) return true;
      }
    }
    return false;
  }

  function shouldTrackUrl(rawUrl) {
    if (!rawUrl || typeof rawUrl !== "string") return false;
    let parsed;
    try {
      parsed = new URL(rawUrl, window.location.href);
    } catch (_) {
      return false;
    }
    if (parsed.origin !== window.location.origin) return false;
    if (SILENT_NETWORK_URL.test(parsed.pathname + parsed.search)) return false;
    return true;
  }

  function extractFetchUrl(input) {
    if (typeof input === "string") return input;
    if (input && typeof input === "object") {
      if (typeof input.url === "string") return input.url;
      if (typeof input.href === "string") return input.href;
    }
    return "";
  }

  function shouldTrackFetch(input, init) {
    if (init && init.keepalive === true) return false;
    if (input && typeof input === "object" && input.keepalive === true) return false;
    if (init && init.signal && init.signal.aborted) return false;
    if (input && typeof input === "object" && input.signal && input.signal.aborted) return false;
    if (hasSilentHeader(init && init.headers)) return false;
    if (hasSilentHeader(input && typeof input === "object" && input.headers)) return false;
    return shouldTrackUrl(extractFetchUrl(input));
  }

  function beginAutoNetworkLoad() {
    const gen = loadGeneration;
    let settled = false;
    let counted = false;
    const timer = setTimeout(() => {
      pendingAutoTimers.delete(timer);
      if (settled || gen !== loadGeneration) return;
      counted = true;
      beginTabLoading();
    }, NETWORK_FAVICON_GRACE_MS);
    pendingAutoTimers.add(timer);

    return function finishAutoLoad() {
      if (settled) return;
      settled = true;
      if (pendingAutoTimers.has(timer)) {
        clearTimeout(timer);
        pendingAutoTimers.delete(timer);
      }
      if (counted) {
        counted = false;
        if (gen === loadGeneration) {
          endTabLoading();
        }
      }
    };
  }

  function installNetworkActivityTracker() {
    const origFetch = window.fetch;
    if (typeof origFetch === "function" && !origFetch.__bagTracked) {
      const wrappedFetch = function (input, init) {
        const done = shouldTrackFetch(input, init) ? beginAutoNetworkLoad() : null;
        let promise;
        try {
          promise = origFetch.apply(this, arguments);
        } catch (err) {
          if (done) done();
          throw err;
        }
        if (done) {
          if (promise && typeof promise.then === "function") {
            promise.then(done, done);
          } else {
            done();
          }
        }
        return promise;
      };
      wrappedFetch.__bagTracked = true;
      try {
        window.fetch = wrappedFetch;
      } catch (_) {
        // read-only fetch property in restricted environments
      }
    }

    const XHR = window.XMLHttpRequest;
    if (typeof XHR === "function" && XHR.prototype && !XHR.prototype.__bagTracked) {
      const origOpen = XHR.prototype.open;
      const origSetHeader = XHR.prototype.setRequestHeader;
      const origSend = XHR.prototype.send;
      if (typeof origOpen === "function" && typeof origSend === "function") {
        XHR.prototype.open = function (method, url) {
          this.__bagUrl = typeof url === "string" ? url : (url ? String(url) : "");
          this.__bagSilent = false;
          return origOpen.apply(this, arguments);
        };
        if (typeof origSetHeader === "function") {
          XHR.prototype.setRequestHeader = function (name, value) {
            if (isSilentHeaderEntry(name, value)) {
              this.__bagSilent = true;
            }
            return origSetHeader.apply(this, arguments);
          };
        }
        XHR.prototype.send = function () {
          if (!this.__bagSilent && shouldTrackUrl(this.__bagUrl)) {
            const done = beginAutoNetworkLoad();
            const finish = () => {
              done();
              if (typeof this.removeEventListener === "function") {
                this.removeEventListener("loadend", finish);
                this.removeEventListener("error", finish);
                this.removeEventListener("abort", finish);
                this.removeEventListener("timeout", finish);
              }
            };
            if (typeof this.addEventListener === "function") {
              this.addEventListener("loadend", finish);
              this.addEventListener("error", finish);
              this.addEventListener("abort", finish);
              this.addEventListener("timeout", finish);
            }
            try {
              return origSend.apply(this, arguments);
            } catch (err) {
              finish();
              throw err;
            }
          }
          return origSend.apply(this, arguments);
        };
        XHR.prototype.__bagTracked = true;
      }
    }
  }

  function isNavigableUrl(href) {
    if (!href || href.startsWith("#")) {
      return null;
    }
    try {
      const url = new URL(href, window.location.href);
      if (url.protocol !== "http:" && url.protocol !== "https:") return null;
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
    pageNavLoading = true;
    syncFaviconState(true);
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
    pageNavLoading = true;
    syncFaviconState(true);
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
    pageNavLoading = false;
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
    syncFaviconState(false);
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

  function resetNavProgress(event) {
    // On bfcache restore (persisted === true) or synthetic pageshow without persisted: false,
    // reset all loading sources so a returned tab never stays stuck spinning.
    // On initial page load (persisted === false), keep genuinely in-flight startup fetches spinning.
    const isInitialLoad = Boolean(event && event.persisted === false);
    if (!isInitialLoad) {
      resetAllTabLoading();
    }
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
    window.addEventListener("pageshow", (event) => {
      resetNavProgress(event);
      syncNow();
      requestAnimationFrame(() => slider.classList.add("is-animated"));
    });
  }

  function isNavigableFormTarget(rawUrl) {
    if (!rawUrl) return true;
    if (rawUrl.startsWith("#")) return false;
    try {
      const parsed = new URL(rawUrl, window.location.href);
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return false;
      if (parsed.origin !== window.location.origin) return false;
      if (SKIP_NAV.test(parsed.pathname + parsed.search)) return false;
      return true;
    } catch (_) {
      return false;
    }
  }

  function initNavigationFeedback() {
    if (navFeedbackInit) return;
    navFeedbackInit = true;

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

    // Show loading feedback on all navigable GET and non-AJAX POST form submissions (skip AJAX, _blank, and downloads)
    document.addEventListener("submit", (event) => {
      const form = event.target;
      if (!form || event.defaultPrevented) return;
      if (
        (typeof form.hasAttribute === "function" && (
          form.hasAttribute("data-kg-form") ||
          form.hasAttribute("data-kg-group-open") ||
          form.hasAttribute("data-kg-search") ||
          form.hasAttribute("data-fg") ||
          form.hasAttribute("data-mg") ||
          form.hasAttribute("data-no-nav-loading") ||
          (form.hasAttribute("data-kg-confirm") && (!form.dataset || form.dataset.kgConfirmed !== "1"))
        ))
      ) {
        return;
      }
      const methodAttr = typeof form.getAttribute === "function" ? form.getAttribute("method") : "";
      const method = (methodAttr || form.method || "get").toLowerCase();
      if (method !== "get" && method !== "post") return;
      if (form.target === "_blank") return;
      const rawAction = typeof form.getAttribute === "function" ? (form.getAttribute("action") || "") : (form.action || "");
      if (!isNavigableFormTarget(rawAction)) return;

      const submitter = event.submitter;
      if (submitter) {
        const subTarget = submitter.formTarget || (typeof submitter.getAttribute === "function" && submitter.getAttribute("formtarget"));
        if (subTarget === "_blank") return;
        const subAction = typeof submitter.getAttribute === "function" ? submitter.getAttribute("formaction") : "";
        if (subAction && !isNavigableFormTarget(subAction)) return;
      }
      startNavProgress();
    });

    window.addEventListener("pageshow", resetNavProgress);

    // When a page asks whether to leave it, and somebody stays, nothing is loading
    window.addEventListener("beforeunload", (event) => {
      setTimeout(() => {
        if (event.defaultPrevented || event.returnValue) hidePageLoading();
      }, 0);
    });
  }

  function initAll() {
    document.querySelectorAll(".tab-segmented-group").forEach(initNav);
  }

  function warmFaviconFrames() {
    if (!reducedMotion()) {
      ensureFaviconFrames();
    }
  }

  // Install network tracking and begin baking favicon frames immediately at script init
  // (before inline body scripts kick off startup fetches or window.load finishes on image-heavy pages).
  installNetworkActivityTracker();
  warmFaviconFrames();

  window.initSlidingTabs = initAll;
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      initAll();
      initNavigationFeedback();
      warmFaviconFrames();
    });
  } else {
    initAll();
    initNavigationFeedback();
  }
})();
