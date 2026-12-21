(function () {
  "use strict";

  const shell = document.getElementById("og-shell");
  if (!shell) return;

  const HAS_KEYBOARD = Boolean(window.matchMedia && window.matchMedia("(hover: hover) and (pointer: fine)").matches);
  shell.classList.toggle("has-kbd", HAS_KEYBOARD);

  const card = document.getElementById("og-card");
  const reviewEl = document.getElementById("og-review");
  const reviewBody = document.getElementById("og-review-body") || reviewEl;
  const chipEl = document.getElementById("og-chip");
  const chipFlame = document.getElementById("og-chip-flame");
  const chipText = document.getElementById("og-chip-text");
  const chipShort = document.getElementById("og-chip-short");
  const chipCheck = document.getElementById("og-chip-check");
  const levelBar = document.getElementById("og-level-bar");
  const toastsEl = document.getElementById("og-toasts");
  const lightboxDlg = document.getElementById("og-lightbox");
  const lightboxFrame = lightboxDlg ? lightboxDlg.querySelector("[data-og-lb-frame]") : null;
  const lightboxCanvas = lightboxDlg ? lightboxDlg.querySelector("[data-og-lb-canvas]") : null;
  const lightboxImg = document.getElementById("og-lightbox-img");
  const lightboxReset = lightboxDlg ? lightboxDlg.querySelector("[data-og-lb-reset]") : null;
  const lightboxLightToggle = document.getElementById("og-lb-light-toggle");
  const lightboxLightPanel = document.getElementById("og-lb-light-panel");
  const lightboxTaxonomy = document.getElementById("og-lb-taxonomy");
  const infoDlg = document.getElementById("og-info-dialog");

  const NEXT_URL = shell.dataset.nextUrl;
  const ANSWER_URL = shell.dataset.answerUrl;
  const REPORT_URL = shell.dataset.reportUrl;
  const HOME_URL = shell.dataset.homeUrl;

  const MASH_GUARD_MS = 400;
  const MAX_DECODED = 16;
  const MAX_HISTORY = 2;

  let busy = false;
  let shownAt = Date.now();
  let readyAt = 0;
  let prefetched = null;
  let prefetchPromise = null;
  let prefetchGen = 0;
  let brightness = 100;
  let contrast = 100;
  let choiceCursor = -1;
  let selectedChoice = "";
  let selectedCardinals = [];

  const CARDINAL_ORDER = ["dorsal", "lateral", "ventral", "frontal", "posterior"];
  const CARDINAL_SET = new Set(CARDINAL_ORDER);
  const CARDINAL_LABELS = {
    dorsal: "Dorsal",
    lateral: "Lateral",
    ventral: "Ventral",
    frontal: "Frontal",
    posterior: "Posterior",
  };
  const OPPOSITE_VIEW = {
    dorsal: "ventral",
    ventral: "dorsal",
    frontal: "posterior",
    posterior: "frontal",
  };
  let stageZoom = null;
  let reviewStageZoom = null;
  let reviewIndex = -1;
  let savedLiveLight = null;
  let lbRowId = "";
  let lbFromReview = false;
  const history = [];
  const decoded = new Map();

  function csrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    if (meta && meta.content) return meta.content;
    const staging = document.cookie.match(/(?:^|;\s*)staging_csrftoken=([^;]+)/);
    if (staging) return decodeURIComponent(staging[1]);
    const match = document.cookie.match(/(?:^|;\s*)(?:staging_)?csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  let tabLoadingActive = false;
  function setLoadingState(on) {
    const want = Boolean(on);
    if (want === tabLoadingActive) return;
    tabLoadingActive = want;
    if (want) {
      if (typeof window.beginTabLoading === "function") {
        window.beginTabLoading();
      } else if (typeof window.setTabLoading === "function") {
        window.setTabLoading(true);
      }
    } else if (typeof window.endTabLoading === "function") {
      window.endTabLoading();
    } else if (typeof window.setTabLoading === "function") {
      window.setTabLoading(false);
    }
  }

  function setButtonSpinner(btn, on) {
    if (!btn) return;
    const existing = btn.querySelector ? btn.querySelector(".og-btn-spinner") : null;
    if (on) {
      if (!btn.getAttribute || btn.getAttribute("aria-busy") !== "true") {
        btn._ogWasDisabled = Boolean(btn.disabled);
      }
      btn.setAttribute("aria-busy", "true");
      if (!existing && typeof document.createElement === "function") {
        const sp = document.createElement("span");
        const isCompact = Boolean(
          (btn.classList && btn.classList.contains("og-skip-btn"))
          || (btn.dataset && btn.dataset.choice === "skip")
          || (btn.getAttribute && btn.getAttribute("data-choice") === "skip")
        );
        sp.className = `og-btn-spinner loading-spinner ${isCompact ? "loading-spinner-xs" : "loading-spinner-sm"} loading-spinner-current`;
        sp.setAttribute("aria-hidden", "true");
        if (typeof btn.prepend === "function") btn.prepend(sp);
        else if (typeof btn.insertBefore === "function") btn.insertBefore(sp, btn.firstChild);
        else if (typeof btn.appendChild === "function") btn.appendChild(sp);
      }
      btn.disabled = true;
    } else {
      btn.removeAttribute("aria-busy");
      if (existing && existing.parentNode) existing.parentNode.removeChild(existing);
      else if (existing && typeof existing.remove === "function") existing.remove();
      if (btn._ogWasDisabled !== undefined) {
        btn.disabled = Boolean(btn._ogWasDisabled);
        delete btn._ogWasDisabled;
      } else {
        btn.disabled = false;
      }
    }
  }

  function isReviewing() {
    return reviewIndex >= 0 && Boolean(reviewEl);
  }

  function activeRoot() {
    return isReviewing() ? reviewEl : card;
  }

  function liveStage() {
    return card ? card.querySelector(".og-stage") : null;
  }

  function livePhase() {
    const st = liveStage();
    return st ? st.dataset.ogPhase : "";
  }

  function reviewableLength() {
    return livePhase() === "result" ? Math.max(0, history.length - 1) : history.length;
  }

  function canStepBack() {
    return !busy && reviewableLength() > 0;
  }

  function syncBackButtons() {
    if (!card) return;
    const total = reviewableLength();
    const enabled = !busy && total > 0;
    card.querySelectorAll("[data-og-back]").forEach((btn) => {
      btn.disabled = !enabled;
      btn.setAttribute("aria-disabled", enabled ? "false" : "true");
      if (btn.classList.contains("og-empty-back")) {
        btn.hidden = total === 0;
      }
    });
  }

  function recordHistory(entry) {
    if (!entry || !entry.card || !entry.result || entry.result.id == null) return;
    const id = String(entry.result.id);
    const item = {
      id,
      card: entry.card,
      result: entry.result,
      flagged: Boolean(entry.flagged),
    };
    if (history.length && history[history.length - 1].id === id) {
      history[history.length - 1] = item;
    } else {
      history.push(item);
      if (history.length > MAX_HISTORY) {
        history.shift();
      }
    }
  }

  function currentStage() {
    const root = activeRoot();
    return root ? root.querySelector(".og-stage") : null;
  }

  function currentPhase() {
    const st = currentStage();
    return st ? st.dataset.ogPhase : "";
  }

  function currentRowId() {
    const st = currentStage();
    return st ? st.dataset.rowId : "";
  }

  function anyDialogOpen() {
    return Boolean(document.querySelector("dialog[open]"));
  }

  function applyFilter() {
    const filter = brightness === 100 && contrast === 100
      ? "none"
      : `brightness(${brightness}%) contrast(${contrast}%)`;
    const isAdjusted = brightness !== 100 || contrast !== 100;
    shell.style.setProperty("--og-photo-filter", filter);
    const root = activeRoot();
    const btn = root ? root.querySelector("[data-og-light-toggle]") : null;
    if (btn) btn.classList.toggle("is-on", isAdjusted);
    if (lightboxLightToggle) lightboxLightToggle.classList.toggle("is-on", isAdjusted);
    [root, lightboxLightPanel].forEach((scope) => {
      if (!scope || typeof scope.querySelector !== "function") return;
      const bEl = scope.querySelector("[data-og-brightness]");
      const cEl = scope.querySelector("[data-og-contrast]");
      if (bEl && Number(bEl.value) !== brightness) bEl.value = String(brightness);
      if (cEl && Number(cEl.value) !== contrast) cEl.value = String(contrast);
    });
  }

  function resetLighting() {
    brightness = 100;
    contrast = 100;
    applyFilter();
  }

  const ZOOM_STEP = 2.5;
  const ZOOM_MAX = 5;
  const TAP_MS = 300;
  const DRAG_SLOP = 4;
  const TAP_SLOP = 10;
  const ZOOM_EASE = !(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

  // Clamped pan, smooth exponential wheel zoom, double-click/double-tap 2.5x toggle, and two-finger pinch
  function makeZoomable(frame, img, resetBtn, onTap) {
    if (!frame || !img) return null;
    let scale = 1;
    let x = 0;
    let y = 0;
    const pointers = new Map();
    let drag = null;
    let pinch = null;
    let downPt = null;
    let moved = false;
    let lastPointerType = "mouse";
    let lastTap = 0;
    let lastDoubleZoomAt = 0;
    let tapTimer = null;

    function isInteractiveTarget(target) {
      return Boolean(target && target.closest && target.closest("button, a[href], input, label, [data-og-lb-light-panel]"));
    }

    function clampPan() {
      if (scale <= 1.01) {
        x = 0;
        y = 0;
        return;
      }
      const fr = frame.getBoundingClientRect();
      const maxX = Math.max(0, (fr.width * (scale - 1)) / 2);
      const maxY = Math.max(0, (fr.height * (scale - 1)) / 2);
      x = Math.max(-maxX, Math.min(maxX, x));
      y = Math.max(-maxY, Math.min(maxY, y));
    }

    function render(animate) {
      if (img.style) {
        img.style.transition = animate && ZOOM_EASE ? "transform 0.18s ease-out" : "none";
      }
      if (scale <= 1.01) {
        scale = 1;
        x = 0;
        y = 0;
        img.style.transform = "";
        frame.classList.remove("is-zoomed", "is-dragging");
        if (resetBtn) resetBtn.hidden = true;
        return;
      }
      clampPan();
      img.style.transform = `translate3d(${x}px, ${y}px, 0) scale(${scale})`;
      frame.classList.add("is-zoomed");
      if (resetBtn) resetBtn.hidden = false;
    }

    function zoomAt(nextScale, clientX, clientY, animate) {
      const clamped = Math.max(1, Math.min(ZOOM_MAX, nextScale));
      if (clamped <= 1.01) {
        scale = 1;
        x = 0;
        y = 0;
        render(animate);
        return;
      }
      const fr = frame.getBoundingClientRect();
      const cx = clientX - (fr.left + fr.width / 2);
      const cy = clientY - (fr.top + fr.height / 2);
      const ratio = clamped / scale;
      x = cx - (cx - x) * ratio;
      y = cy - (cy - y) * ratio;
      scale = clamped;
      render(animate);
    }

    function reset() {
      if (tapTimer) {
        clearTimeout(tapTimer);
        tapTimer = null;
      }
      lastTap = 0;
      scale = 1;
      x = 0;
      y = 0;
      drag = null;
      pinch = null;
      moved = false;
      pointers.clear();
      render(false);
    }

    frame.addEventListener("dragstart", (e) => {
      e.preventDefault();
    });

    frame.addEventListener("dblclick", (e) => {
      if (isInteractiveTarget(e.target)) return;
      e.preventDefault();
      if (Date.now() - lastDoubleZoomAt < 100) return;
      if (tapTimer) {
        clearTimeout(tapTimer);
        tapTimer = null;
      }
      lastTap = 0;
      lastDoubleZoomAt = Date.now();
      if (scale > 1.01) zoomAt(1, e.clientX, e.clientY, true);
      else zoomAt(ZOOM_STEP, e.clientX, e.clientY, true);
    });

    frame.addEventListener("wheel", (e) => {
      if (isInteractiveTarget(e.target)) return;
      e.preventDefault();
      const dy = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;
      const factor = Math.min(1.25, Math.max(0.8, Math.exp(-dy * 0.002)));
      zoomAt(scale * factor, e.clientX, e.clientY, false);
    }, { passive: false });

    frame.addEventListener("pointerdown", (e) => {
      if (isInteractiveTarget(e.target)) return;
      if (e.button !== 0 && e.pointerType === "mouse") return;
      lastPointerType = e.pointerType || "mouse";
      if (pointers.size === 0) {
        downPt = { x: e.clientX, y: e.clientY };
        moved = false;
      }
      pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      try { frame.setPointerCapture(e.pointerId); } catch (_err) { /* ignore */ }
      if (pointers.size === 2) {
        const pts = Array.from(pointers.values());
        const dist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y) || 1;
        pinch = {
          dist,
          scale,
          midX: (pts[0].x + pts[1].x) / 2,
          midY: (pts[0].y + pts[1].y) / 2,
        };
        drag = null;
        moved = true;
        frame.classList.add("is-dragging");
      } else if (pointers.size === 1 && scale > 1.01) {
        drag = { id: e.pointerId, ox: e.clientX - x, oy: e.clientY - y, sx: e.clientX, sy: e.clientY };
        frame.classList.add("is-dragging");
      }
    });

    frame.addEventListener("pointermove", (e) => {
      if (!pointers.has(e.pointerId)) return;
      pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (pinch && pointers.size >= 2) {
        const pts = Array.from(pointers.values());
        const dist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y) || 1;
        const midX = (pts[0].x + pts[1].x) / 2;
        const midY = (pts[0].y + pts[1].y) / 2;
        x += midX - pinch.midX;
        y += midY - pinch.midY;
        pinch.midX = midX;
        pinch.midY = midY;
        zoomAt(pinch.scale * (dist / pinch.dist), midX, midY, false);
      } else if (drag && drag.id === e.pointerId) {
        if (!moved && Math.hypot(e.clientX - drag.sx, e.clientY - drag.sy) > DRAG_SLOP) {
          moved = true;
        }
        x = e.clientX - drag.ox;
        y = e.clientY - drag.oy;
        render(false);
      } else if (downPt && !moved && Math.hypot(e.clientX - downPt.x, e.clientY - downPt.y) > TAP_SLOP) {
        moved = true;
      }
    });

    function endPointer(e) {
      if (!pointers.delete(e.pointerId)) return;
      if (pinch && pointers.size === 1) {
        pinch = null;
        if (scale > 1.01) {
          const [remId, remPt] = Array.from(pointers.entries())[0];
          drag = { id: remId, ox: remPt.x - x, oy: remPt.y - y, sx: remPt.x, sy: remPt.y };
        }
      } else if (pointers.size < 2) {
        pinch = null;
      }
      if (drag && drag.id === e.pointerId) drag = null;
      if (!drag && !pinch) {
        frame.classList.remove("is-dragging");
      }
    }
    frame.addEventListener("pointerup", endPointer);
    frame.addEventListener("pointercancel", endPointer);
    frame.addEventListener("lostpointercapture", endPointer);

    frame.addEventListener("click", (e) => {
      if (isInteractiveTarget(e.target)) return;
      if (moved) return;
      const now = Date.now();
      if (now - lastTap < TAP_MS) {
        if (tapTimer) {
          clearTimeout(tapTimer);
          tapTimer = null;
        }
        lastTap = 0;
        lastDoubleZoomAt = now;
        if (scale > 1.01) zoomAt(1, e.clientX, e.clientY, true);
        else zoomAt(ZOOM_STEP, e.clientX, e.clientY, true);
        return;
      }
      lastTap = now;
      if (onTap && scale <= 1.01) {
        tapTimer = setTimeout(() => {
          tapTimer = null;
          if (scale <= 1.01 && !moved) onTap(e, lastPointerType);
        }, TAP_MS);
      }
    });
    if (resetBtn) resetBtn.addEventListener("click", reset);

    return {
      reset,
      zoomed: () => scale > 1.01,
      scale: () => scale,
    };
  }

  function syncCanvasAspect(canvas, img, frame) {
    if (!img) return;
    const nw = Number(img.naturalWidth) || 0;
    const nh = Number(img.naturalHeight) || 0;
    if (nw <= 0 || nh <= 0) return;
    const ar = Math.round((nw / nh) * 10000) / 10000;
    if (!Number.isFinite(ar) || ar <= 0) return;
    if (canvas && canvas.style) canvas.style.aspectRatio = String(ar);
    if (frame && frame.style && typeof frame.style.setProperty === "function") {
      frame.style.setProperty("--og-ar", String(ar));
    }
  }

  const lbZoom = makeZoomable(lightboxFrame, lightboxCanvas || lightboxImg, lightboxReset, null);

  function bindStageZoom(root) {
    const targetRoot = root || activeRoot();
    const st = targetRoot ? targetRoot.querySelector(".og-stage") : null;
    const frame = st ? st.querySelector("[data-og-frame]") : null;
    const canvas = st ? st.querySelector("[data-og-canvas]") : null;
    const img = st ? st.querySelector("[data-og-img]") : null;
    if (img) {
      if (img.complete && img.naturalWidth && img.naturalHeight) {
        syncCanvasAspect(canvas, img, frame);
      }
      if (typeof img.addEventListener === "function") {
        img.addEventListener("load", () => syncCanvasAspect(canvas, img, frame));
      }
    }
    const zoom = st
      ? makeZoomable(
        frame,
        canvas || img,
        st.querySelector("[data-og-zoom-reset]"),
        (_ev, pointerType) => {
          if (pointerType === "touch" && frame && frame.classList.contains("og-photo-frame--result")) {
            frame.classList.toggle("is-veil-off");
            return;
          }
          openLightbox(st);
        }
      )
      : null;
    if (targetRoot === reviewEl) reviewStageZoom = zoom;
    else stageZoom = zoom;
    return zoom;
  }

  function decodeImage(url) {
    if (!url) return Promise.resolve();
    if (decoded.has(url)) {
      const existing = decoded.get(url);
      decoded.delete(url);
      decoded.set(url, existing);
      return existing;
    }
    const img = new Image();
    img.decoding = "async";
    const promise = new Promise((resolve) => {
      img.onload = () => {
        if (typeof img.decode === "function") {
          img.decode().catch(() => {}).finally(resolve);
        } else {
          resolve();
        }
      };
      img.onerror = () => resolve();
    });
    img.src = url;
    decoded.set(url, promise);
    if (decoded.size > MAX_DECODED) {
      const oldest = decoded.keys().next().value;
      decoded.delete(oldest);
    }
    return promise;
  }

  function upgradeLargeCrop() {
    const st = currentStage();
    if (!st) return;
    const img = st.querySelector("[data-og-img]");
    if (!img) return;
    const large = img.dataset.srcLarge;
    if (!large || img.src.endsWith(large)) return;
    decodeImage(large).then(() => {
      if (img.isConnected && img.dataset.srcLarge === large) {
        img.src = large;
      }
    });
  }

  function safeSameOriginUrl(raw) {
    if (!raw || typeof raw !== "string") return "";
    try {
      const u = new URL(raw, window.location.href);
      if (u.origin === window.location.origin && (u.protocol === "http:" || u.protocol === "https:")) {
        return u.href;
      }
    } catch (_err) {
      return "";
    }
    return "";
  }

  function preloadQuestionImages(q) {
    if (!q) return;
    if (q.crop_small) decodeImage(q.crop_small);
    if (q.crop_large) decodeImage(q.crop_large);
  }

  function updateChip(chip) {
    if (!chip) return;
    if (chipText) chipText.textContent = `${chip.today} today · goal ${chip.goal}`;
    if (chipShort) chipShort.textContent = `${chip.today} of ${chip.goal}`;
    const n = Number(chip.streak) || 0;
    const step = chip.streak_step || "none";
    const lit = Boolean(chip.goal_met);
    if (chipFlame) {
      chipFlame.className = `fi fi-rr-flame scale-${step}`;
    }
    if (chipEl) {
      const wasLit = chipEl.classList.contains("is-lit");
      Array.from(chipEl.classList).forEach((cls) => {
        if (cls.startsWith("scale-")) chipEl.classList.remove(cls);
      });
      if (lit && !wasLit) {
        chipEl.classList.remove("pop");
        void chipEl.offsetWidth;
        chipEl.classList.add("pop");
      }
      chipEl.classList.toggle("is-lit", lit);
      if (lit) {
        chipEl.classList.add(`scale-chip-${step}`);
        if (step === "excellent") chipEl.classList.add("scale-glow");
      }
      chipEl.title = `${n}-day streak. ${chip.today} of ${chip.goal} today.${lit ? " Today's goal done!" : ""}`;
    }
    if (chipCheck) chipCheck.hidden = !lit;
    if (levelBar && typeof chip.level_progress === "number") {
      const pct = Math.max(0, Math.min(100, Math.round(chip.level_progress * 100)));
      levelBar.style.width = `${pct}%`;
      const track = levelBar.parentElement;
      if (track) track.setAttribute("aria-valuenow", String(pct));
    }
    if (window.GameProgressPopover && typeof window.GameProgressPopover.update === "function") {
      window.GameProgressPopover.update(chip);
    }
  }

  function showToast(ev, delay) {
    if (!ev || !window.GamePopups) return;
    window.GamePopups.show(ev, { container: toastsEl, delay: delay || 0 });
  }

  function showEvents(events) {
    if (!Array.isArray(events) || !events.length) return;
    if (window.GameProgressPopover && typeof window.GameProgressPopover.recordEvents === "function") {
      window.GameProgressPopover.recordEvents(events);
    }
    if (window.GamePopups) {
      window.GamePopups.showAll(events, { container: toastsEl });
    }
    if (window.GameConfetti) {
      events.forEach((ev) => window.GameConfetti.forEvent(ev));
    }
  }

  function showInlineError(msg, retryFn) {
    const err = card ? card.querySelector("[data-og-error]") : null;
    if (!err) return;
    err.textContent = "";
    if (!msg) {
      err.hidden = true;
      return;
    }
    if (typeof retryFn === "function" && typeof document.createElement === "function") {
      const textSpan = document.createElement("span");
      textSpan.textContent = msg;
      const retryBtn = document.createElement("button");
      retryBtn.type = "button";
      retryBtn.className = "btn-secondary og-retry-btn";
      retryBtn.setAttribute("data-testid", "og-retry");
      retryBtn.textContent = "Retry";
      retryBtn.addEventListener("click", () => {
        showInlineError("");
        retryFn();
      });
      if (typeof err.append === "function") err.append(textSpan, retryBtn);
      else if (typeof err.appendChild === "function") {
        err.appendChild(textSpan);
        err.appendChild(retryBtn);
      }
    } else {
      err.textContent = msg;
    }
    err.hidden = false;
  }

  function isCardinalDisabled(key) {
    if (!CARDINAL_SET.has(key)) return false;
    if (selectedCardinals.includes(key)) return false;
    const opp = OPPOSITE_VIEW[key];
    if (opp && selectedCardinals.includes(opp)) return true;
    return selectedCardinals.length >= 3;
  }

  function formatTiltedDisplay(picks) {
    return CARDINAL_ORDER.filter((k) => picks.includes(k)).map((k) => CARDINAL_LABELS[k]).join(" + ");
  }

  function syncChoiceUi() {
    const grid = card ? card.querySelector(".og-choices") : null;
    if (grid) {
      grid.setAttribute("role", "group");
    }
    const btns = choiceButtons();
    btns.forEach((btn, idx) => {
      const k = btn.dataset.choice;
      const isCard = CARDINAL_SET.has(k);
      const multiOn = isCard && selectedCardinals.includes(k);
      const singleOn = !isCard && k === selectedChoice;
      const disabledOpt = isCardinalDisabled(k);

      btn.setAttribute("role", isCard ? "checkbox" : "radio");
      btn.classList.toggle("is-multi-selected", multiOn);
      btn.classList.toggle("is-selected", singleOn);
      btn.classList.toggle("is-disabled-opt", disabledOpt);
      btn.classList.toggle("is-key-focus", idx === choiceCursor);
      btn.setAttribute("aria-checked", (multiOn || singleOn) ? "true" : "false");
      if (disabledOpt) btn.setAttribute("aria-disabled", "true");
      else btn.removeAttribute("aria-disabled");
    });

    const submitBtn = card ? card.querySelector("[data-testid='og-submit']") : null;
    if (submitBtn) submitBtn.disabled = !selectedChoice;

    const hint = card ? card.querySelector("[data-og-submit-hint]") : null;
    if (hint) {
      if (selectedCardinals.length >= 2) {
        hint.classList.remove("is-hidden");
        hint.classList.add("is-tilted-summary", "is-ready");
        hint.textContent = `Tilted: ${formatTiltedDisplay(selectedCardinals)}`;
      } else {
        hint.classList.remove("is-hidden", "is-tilted-summary", "is-ready");
        hint.textContent = "Pick up to 3.";
      }
    }
    showInlineError("");
  }

  function selectChoice(choiceKey) {
    if (busy || currentPhase() !== "question") return;
    const btns = choiceButtons();
    const key = choiceKey || "";
    if (!key) return;

    const btnIdx = btns.findIndex((b) => b.dataset.choice === key);
    if (CARDINAL_SET.has(key)) {
      if (isCardinalDisabled(key)) return;
      const existingIdx = selectedCardinals.indexOf(key);
      if (existingIdx >= 0) {
        selectedCardinals.splice(existingIdx, 1);
      } else if (selectedCardinals.length < 3) {
        selectedCardinals.push(key);
      }
      if (selectedCardinals.length === 1) {
        selectedChoice = selectedCardinals[0];
      } else if (selectedCardinals.length >= 2 && selectedCardinals.length <= 3) {
        selectedChoice = selectedCardinals.slice().sort().join("+");
      } else {
        selectedChoice = "";
      }
      choiceCursor = btnIdx;
      syncChoiceUi();
      if (btnIdx >= 0) btns[btnIdx].scrollIntoView({ block: "nearest" });
      return;
    }

    // Exclusive option (Unclear): clears any checked cardinals
    selectedCardinals = [];
    selectedChoice = selectedChoice === key ? "" : key;
    choiceCursor = btnIdx;
    syncChoiceUi();
    if (btnIdx >= 0) btns[btnIdx].scrollIntoView({ block: "nearest" });
  }

  function mountCard(html, opts) {
    if (!card) return;
    const resetLight = !opts || opts.resetLight !== false;
    card.innerHTML = html;
    choiceCursor = -1;
    selectedChoice = "";
    selectedCardinals = [];
    bindStageZoom(card);
    if (resetLight) resetLighting();
    else applyFilter();
    shownAt = Date.now();
    readyAt = livePhase() === "result" ? performance.now() + MASH_GUARD_MS : 0;
    syncBackButtons();
    upgradeLargeCrop();
    if (typeof document.dispatchEvent === "function" && typeof CustomEvent === "function") {
      document.dispatchEvent(new CustomEvent("game:item-shown"));
    }
    const nextBtn = card.querySelector("[data-og-next]");
    if (nextBtn) nextBtn.focus();
  }

  function buildReviewFlagNote() {
    const note = document.createElement("p");
    note.className = "og-flagged-note";
    note.setAttribute("role", "status");
    note.dataset.testid = "og-flagged-note";
    const icon = document.createElement("i");
    icon.className = "fi fi-rr-flag";
    icon.setAttribute("aria-hidden", "true");
    const label = document.createElement("span");
    label.textContent = "Flagged for curator review.";
    note.append(icon, label);
    return note;
  }

  function buildReviewFoot() {
    const foot = document.createElement("div");
    foot.className = "og-panel-foot og-panel-foot-review";
    foot.dataset.testid = "og-review-foot";

    const returnBtn = document.createElement("button");
    returnBtn.type = "button";
    returnBtn.className = "btn-primary og-review-return";
    returnBtn.dataset.ogReviewReturn = "";
    returnBtn.dataset.testid = "og-review-return";
    const returnSpan = document.createElement("span");
    returnSpan.textContent = "Back to game";
    returnBtn.append(returnSpan);

    foot.append(returnBtn);
    return foot;
  }

  function renderReviewEntry(idx) {
    if (!reviewEl || !reviewBody || !card) return;
    const total = reviewableLength();
    if (total <= 0) return;

    const clamped = Math.max(0, Math.min(total - 1, idx));
    const entry = history[clamped];
    if (!entry) return;

    if (!isReviewing()) {
      toggleLightingPanel(false);
      if (window.GameProgressPopover && typeof window.GameProgressPopover.close === "function") {
        window.GameProgressPopover.close();
      }
      savedLiveLight = { brightness, contrast };
    }

    reviewIndex = clamped;
    reviewBody.innerHTML = entry.card;

    const st = reviewBody.querySelector(".og-stage");
    if (st) {
      st.dataset.ogPhase = "review";
      const lightPanel = st.querySelector("#og-light-panel");
      if (lightPanel) lightPanel.id = "og-review-light-panel";
      const taxScript = st.querySelector("#og-card-taxonomy");
      if (taxScript) taxScript.id = "og-review-taxonomy";
      const lightToggle = st.querySelector("[data-og-light-toggle]");
      if (lightToggle) lightToggle.setAttribute("aria-controls", "og-review-light-panel");
      st.querySelectorAll("[autofocus]").forEach((el) => el.removeAttribute("autofocus"));

      const panel = st.querySelector(".og-panel");
      if (panel) {
        if (entry.flagged) {
          const panelBody = panel.querySelector(".og-panel-body");
          if (panelBody) panelBody.prepend(buildReviewFlagNote());
          else panel.prepend(buildReviewFlagNote());
        }
        const oldFoot = panel.querySelector(".og-panel-foot");
        const newFoot = buildReviewFoot();
        if (oldFoot) oldFoot.replaceWith(newFoot);
        else panel.append(newFoot);
      }
    }

    reviewEl.hidden = false;
    bindStageZoom(reviewEl);
    resetLighting();
    upgradeLargeCrop();

    const returnBtn = reviewEl.querySelector("[data-testid='og-review-return']") || reviewEl.querySelector("[data-og-review-return]");
    if (returnBtn && typeof returnBtn.focus === "function") {
      returnBtn.focus();
    }
  }

  function openReview() {
    if (busy || !reviewEl || !card) return;
    const total = reviewableLength();
    if (total <= 0) return;
    renderReviewEntry(total - 1);
  }

  function exitReview() {
    if (!isReviewing()) return false;
    reviewIndex = -1;
    reviewStageZoom = null;
    if (reviewBody) {
      reviewBody.innerHTML = "";
    }
    if (reviewEl) {
      reviewEl.hidden = true;
    }
    if (savedLiveLight) {
      brightness = savedLiveLight.brightness;
      contrast = savedLiveLight.contrast;
      savedLiveLight = null;
    }
    applyFilter();
    syncBackButtons();
    if (card) {
      if (livePhase() === "result") {
        const nextBtn = card.querySelector("[data-og-next]");
        if (nextBtn) nextBtn.focus();
      } else if (livePhase() === "question" && choiceCursor >= 0) {
        const btns = choiceButtons();
        if (btns[choiceCursor]) btns[choiceCursor].focus();
      } else {
        const backBtn = card.querySelector("[data-og-back]");
        if (backBtn && !backBtn.disabled && !backBtn.hidden) backBtn.focus();
      }
    }
    return true;
  }

  async function postJson(url, body, silent) {
    const headers = {
      "Content-Type": "application/json",
      "X-CSRFToken": csrfToken(),
    };
    if (silent) {
      headers["X-Background-Prefetch"] = "1";
    }
    const res = await fetch(url, {
      method: "POST",
      headers,
      body: JSON.stringify(body || {}),
    });
    const data = await res.json().catch(() => ({}));
    return { ok: res.ok, status: res.status, data };
  }

  function invalidatePrefetch() {
    prefetchGen += 1;
    prefetched = null;
    prefetchPromise = null;
  }

  function prefetchNext() {
    invalidatePrefetch();
    if (!NEXT_URL) return;
    const gen = prefetchGen;
    prefetchPromise = postJson(NEXT_URL, {}, true)
      .then((res) => {
        if (gen !== prefetchGen) return null;
        if (res.ok && res.data && res.data.card) {
          prefetched = res.data;
          preloadQuestionImages(res.data.q);
        }
        return prefetched;
      })
      .catch(() => null);
  }

  async function submitChoice(choice, triggerBtn) {
    if (busy || isReviewing() || !card || currentPhase() !== "question") return;
    const rowId = currentRowId();
    if (!rowId) return;

    const btn = triggerBtn || (
      choice === "skip"
        ? card.querySelector('[data-choice="skip"]')
        : card.querySelector("[data-testid='og-submit']")
    );
    busy = true;
    syncBackButtons();
    card.setAttribute("aria-busy", "true");
    setLoadingState(true);
    setButtonSpinner(btn, true);
    showInlineError("");
    const seconds = Math.max(0, Math.round((Date.now() - shownAt) / 1000));

    try {
      const res = await postJson(ANSWER_URL, { id: rowId, choice, seconds });
      if (!res.ok) {
        showInlineError(
          (res.data && res.data.error) || "Could not record your answer. Please try again.",
          res.status >= 500 ? () => submitChoice(choice, btn) : null
        );
        return;
      }
      const isUnclear = choice === "unclear" || Boolean(res.data.result && res.data.result.verdict === "unclear");
      if (window.GameProgressPopover && typeof window.GameProgressPopover.recordAnswer === "function") {
        window.GameProgressPopover.recordAnswer(!res.data.skipped && !isUnclear);
      }
      if (res.data.chip) updateChip(res.data.chip);
      if (window.GameConfetti) {
        if (res.data.celebrate) {
          window.GameConfetti.burst(res.data.celebrate);
        } else if (
          res.data.celebrate === undefined &&
          !res.data.skipped &&
          res.data.result &&
          res.data.result.verdict !== "wrong" &&
          Number(res.data.result.points) > 0
        ) {
          window.GameConfetti.celebrateForPoints({
            points: res.data.result.points,
            verified: res.data.result.kind === "check" && (res.data.result.verdict === "right" || res.data.result.verdict === "partly"),
            complete: res.data.result.verdict === "right",
          });
        }
      }
      if (Array.isArray(res.data.events)) {
        showEvents(res.data.events);
      }
      if (!res.data.skipped && res.data.card && res.data.result) {
        recordHistory({ card: res.data.card, result: res.data.result });
      }
      if (res.data.card) {
        const keepLight = !res.data.skipped;
        mountCard(res.data.card, { resetLight: !keepLight });
        if (livePhase() === "result") {
          prefetchNext();
        }
      }
    } catch (_err) {
      showInlineError("Network error while saving your answer. Please try again.", () => submitChoice(choice, btn));
    } finally {
      busy = false;
      setLoadingState(false);
      setButtonSpinner(btn, false);
      card.removeAttribute("aria-busy");
      syncBackButtons();
    }
  }

  async function advanceToNext(triggerBtn) {
    if (busy || isReviewing() || !card) return;
    if (performance.now() < readyAt) return;
    if (prefetched && prefetched.card) {
      const ready = prefetched;
      invalidatePrefetch();
      mountCard(ready.card, { resetLight: true });
      return;
    }

    const btn = triggerBtn || card.querySelector("[data-og-next]");
    busy = true;
    syncBackButtons();
    card.setAttribute("aria-busy", "true");
    setLoadingState(true);
    setButtonSpinner(btn, true);
    showInlineError("");
    try {
      const pending = prefetchPromise;
      const gen = prefetchGen;
      const ready = pending ? await pending : null;
      if (gen === prefetchGen) invalidatePrefetch();
      if (ready && ready.card) {
        mountCard(ready.card, { resetLight: true });
        return;
      }
      const res = await postJson(NEXT_URL, {});
      if (res.ok && res.data && res.data.card) {
        mountCard(res.data.card, { resetLight: true });
      } else {
        showInlineError(
          (res.data && res.data.error) || "Could not load the next photo. Please try again.",
          () => {
            readyAt = 0;
            advanceToNext(btn);
          }
        );
      }
    } catch (_err) {
      showInlineError(
        "Network error while loading the next photo. Please try again.",
        () => {
          readyAt = 0;
          advanceToNext(btn);
        }
      );
    } finally {
      busy = false;
      setLoadingState(false);
      setButtonSpinner(btn, false);
      card.removeAttribute("aria-busy");
      syncBackButtons();
    }
  }

  // Route empty-state Exit buttons through the unified Session summary recap modal
  if (typeof shell.addEventListener === "function") {
    shell.addEventListener("click", (e) => {
      const exitLink = e.target && e.target.closest ? e.target.closest("[data-game-exit]") : null;
      if (!exitLink) return;
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      if (window.GameExitModal && typeof window.GameExitModal.open === "function") {
        e.preventDefault();
        window.GameExitModal.open({
          onConfetti: () => window.GameConfetti && window.GameConfetti.burst(),
        });
      }
    });
  }

  // Info dialog footer controls: walkthrough launch and consent modal handoff
  if (infoDlg && typeof infoDlg.addEventListener === "function") {
    infoDlg.addEventListener("click", (e) => {
      if (e.target && e.target.closest && e.target.closest("[data-og-walkthrough]")) {
        if (typeof infoDlg.close === "function" && infoDlg.open) infoDlg.close();
        else infoDlg.removeAttribute("open");
        if (window.gameTour && typeof window.gameTour.open === "function") {
          window.gameTour.open();
        }
        return;
      }
      if (e.target && e.target.closest && e.target.closest("[data-open-consent]")) {
        if (typeof infoDlg.close === "function" && infoDlg.open) infoDlg.close();
        else infoDlg.removeAttribute("open");
      }
    });
  }

  // Click & form submit delegation inside the live stage card
  if (card) {
    card.addEventListener("click", (e) => {
      const backBtn = e.target.closest("[data-og-back]");
      if (backBtn) {
        if (canStepBack()) openReview();
        return;
      }
      const choiceBtn = e.target.closest("[data-choice]");
      if (choiceBtn) {
        if (choiceBtn.dataset.choice === "skip") {
          submitChoice("skip", choiceBtn);
        } else {
          selectChoice(choiceBtn.dataset.choice);
        }
        return;
      }
      const nextBtn = e.target.closest("[data-og-next]");
      if (nextBtn) {
        advanceToNext(nextBtn);
        return;
      }
      if (e.target.closest("[data-og-expand]")) {
        openLightbox(e.target.closest(".og-stage"));
        return;
      }
      if (e.target.closest("[data-og-flag-open]")) {
        openReportDialog();
        return;
      }
      const lightBtn = e.target.closest("[data-og-light-toggle]");
      if (lightBtn) {
        toggleLightingPanel();
        return;
      }
      if (e.target.closest("[data-og-light-reset]")) {
        resetLighting();
      }
    });

    card.addEventListener("submit", (e) => {
      const form = e.target.closest("[data-og-form='answer']");
      if (!form) return;
      e.preventDefault();
      if (!selectedChoice) return;
      submitChoice(selectedChoice, form.querySelector("[data-testid='og-submit']"));
    });

    // Lighting range inputs
    card.addEventListener("input", (e) => {
      if (e.target.matches("[data-og-brightness]")) {
        brightness = Number(e.target.value) || 100;
        applyFilter();
      } else if (e.target.matches("[data-og-contrast]")) {
        contrast = Number(e.target.value) || 100;
        applyFilter();
      }
    });
  }

  // Click and lighting delegation inside the read-only review stage
  if (reviewEl) {
    reviewEl.addEventListener("click", (e) => {
      if (e.target.closest("[data-og-review-return]")) {
        exitReview();
        return;
      }
      if (e.target.closest("[data-og-expand]")) {
        openLightbox(e.target.closest(".og-stage"));
        return;
      }
      if (e.target.closest("[data-og-flag-open]")) {
        openReportDialog();
        return;
      }
      if (e.target.closest("[data-og-light-toggle]")) {
        toggleLightingPanel();
        return;
      }
      if (e.target.closest("[data-og-light-reset]")) {
        resetLighting();
      }
    });
    reviewEl.addEventListener("input", (e) => {
      if (e.target.matches("[data-og-brightness]")) {
        brightness = Number(e.target.value) || 100;
        applyFilter();
      } else if (e.target.matches("[data-og-contrast]")) {
        contrast = Number(e.target.value) || 100;
        applyFilter();
      }
    });
  }
  function closeLightbox() {
    if (!lightboxDlg) return;
    toggleLightboxLightingPanel(false);
    renderLightboxTaxonomy(null);
    if (lbZoom) lbZoom.reset();
    if (typeof lightboxDlg.close === "function" && lightboxDlg.open) lightboxDlg.close();
    else lightboxDlg.removeAttribute("open");
  }

  // Lightbox modal
  let lbPointerDownOnBackdrop = null;
  let lbLightPointerInside = false;
  let lbLightDismissedOnDown = false;
  let lbSkipBackdropClose = false;
  if (lightboxDlg && lightboxImg) {
    lightboxDlg.addEventListener("pointerdown", (e) => {
      lbPointerDownOnBackdrop = e.target === lightboxDlg;
    });
    lightboxDlg.addEventListener("click", (e) => {
      const dismissedLight = lbLightDismissedOnDown;
      const skipBackdrop = lbSkipBackdropClose;
      const startedOnBackdrop = lbPointerDownOnBackdrop;
      lbLightDismissedOnDown = false;
      lbSkipBackdropClose = false;
      lbPointerDownOnBackdrop = null;
      if (e.target.closest("[data-og-lb-flag]")) {
        flagActiveLightboxPhoto();
        return;
      }
      if (e.target.closest("[data-og-lb-light-toggle]")) {
        toggleLightboxLightingPanel();
        return;
      }
      if (e.target.closest("[data-og-light-reset]")) {
        resetLighting();
        return;
      }
      if (e.target.closest("[data-og-lightbox-close]")) {
        closeLightbox();
        return;
      }
      if (dismissedLight || skipBackdrop) return;
      if (e.target === lightboxDlg && startedOnBackdrop !== false) {
        closeLightbox();
      }
    });
    lightboxDlg.addEventListener("input", (e) => {
      if (e.target.matches("[data-og-brightness]")) {
        brightness = Number(e.target.value) || 100;
        applyFilter();
      } else if (e.target.matches("[data-og-contrast]")) {
        contrast = Number(e.target.value) || 100;
        applyFilter();
      }
    });

    // Touch swipe-down closes lightbox when not zoomed (matching Classic #lightbox)
    const SWIPE_DOWN_MIN = 80;
    const SWIPE_QUICK = 30;
    const SWIPE_SPEED = 0.5;
    const SWIPE_EDGE = 16;
    let swipeStart = null;
    const swipeFingers = new Set();

    lightboxDlg.addEventListener("pointerdown", (e) => {
      if (e.pointerType !== "touch") return;
      swipeFingers.add(e.pointerId);
      if (swipeFingers.size > 1) {
        swipeStart = null;
        return;
      }
      if (!lightboxDlg.open || (lbZoom && lbZoom.zoomed())) {
        swipeStart = null;
        return;
      }
      const winW = typeof window.innerWidth === "number" ? window.innerWidth : 1024;
      const edge = e.clientX < SWIPE_EDGE || e.clientX > winW - SWIPE_EDGE;
      const busyHere = Boolean(
        e.target && e.target.closest && e.target.closest("input, select, button, [data-og-lb-light-panel]")
      );
      swipeStart = (edge || busyHere)
        ? null
        : { id: e.pointerId, x: e.clientX, y: e.clientY, t: e.timeStamp || Date.now() };
    }, true);

    const endLightboxSwipe = (e) => {
      if (!swipeFingers.delete(e.pointerId) || !swipeStart || swipeStart.id !== e.pointerId) return;
      const s = swipeStart;
      swipeStart = null;
      if (e.type !== "pointerup" || !lightboxDlg.open || (lbZoom && lbZoom.zoomed())) return;
      const dx = e.clientX - s.x;
      const dy = e.clientY - s.y;
      const dt = Math.max(1, (e.timeStamp || Date.now()) - s.t);
      const quick = dy >= SWIPE_QUICK && (dy / dt) >= SWIPE_SPEED;
      if (dy > 1.5 * Math.abs(dx) && (dy >= SWIPE_DOWN_MIN || quick)) {
        closeLightbox();
        if (typeof document.addEventListener === "function") {
          const eat = (c) => { c.stopPropagation(); c.preventDefault(); };
          document.addEventListener("click", eat, true);
          setTimeout(() => {
            if (typeof document.removeEventListener === "function") {
              document.removeEventListener("click", eat, true);
            }
          }, 400);
        }
      }
    };
    lightboxDlg.addEventListener("pointerup", endLightboxSwipe, true);
    lightboxDlg.addEventListener("pointercancel", endLightboxSwipe, true);
  }

  function choiceButtons() {
    return card ? Array.from(card.querySelectorAll(".og-choice-btn")) : [];
  }

  function highlightChoice(idx) {
    const btns = choiceButtons();
    if (!btns.length) {
      choiceCursor = -1;
      return;
    }
    if (document.activeElement && document.activeElement.closest && document.activeElement.closest("[data-og-back]")) {
      document.activeElement.blur();
    }
    const clamped = ((idx % btns.length) + btns.length) % btns.length;
    choiceCursor = clamped;
    btns.forEach((btn, i) => {
      btn.classList.toggle("is-key-focus", i === choiceCursor);
    });
    btns[choiceCursor].scrollIntoView({ block: "nearest" });
  }

  function choiceColumns() {
    const grid = card ? card.querySelector(".og-choices") : null;
    if (!grid) return 1;
    const cs = getComputedStyle(grid);
    if (cs.display !== "grid") return 1;
    const cols = cs.gridTemplateColumns.trim().split(/\s+/).filter(Boolean).length;
    return Math.max(1, cols);
  }

  function toggleLightboxLightingPanel(forceState) {
    if (!lightboxLightPanel || !lightboxLightToggle) return false;
    const shouldOpen = typeof forceState === "boolean" ? forceState : lightboxLightPanel.hidden;
    lightboxLightPanel.hidden = !shouldOpen;
    lightboxLightToggle.setAttribute("aria-expanded", shouldOpen ? "true" : "false");
    if (shouldOpen) {
      const bEl = lightboxLightPanel.querySelector("[data-og-brightness]");
      if (bEl && typeof bEl.focus === "function") bEl.focus();
    }
    return true;
  }

  function readStageTaxonomy(stage) {
    if (!stage || typeof stage.querySelector !== "function") return null;
    const holder = stage.querySelector("[data-og-taxonomy-json]");
    const scriptEl = holder ? (holder.querySelector("script") || holder) : null;
    if (!scriptEl || !scriptEl.textContent) return null;
    try {
      const parsed = JSON.parse(scriptEl.textContent);
      return parsed && parsed.has_any && Array.isArray(parsed.ranks) ? parsed : null;
    } catch (_err) {
      return null;
    }
  }

  const LB_RANKS = ["subfamily", "tribe", "genus", "species"];
  const LB_SOURCE_LABELS = {
    truth: "Validated ID",
    ai: "AI ID",
    players: "Player ID",
    expert: "Player ID, backed by an expert",
  };

  function renderLightboxTaxonomy(tax, showEmpty) {
    if (!lightboxTaxonomy) return;
    lightboxTaxonomy.textContent = "";
    const byRank = {};
    if (tax && tax.has_any && Array.isArray(tax.ranks)) {
      tax.ranks.forEach((rk) => {
        if (rk && rk.rank) byRank[String(rk.rank)] = rk;
      });
    }
    const hasAnyName = LB_RANKS.some((rkKey) => Boolean(byRank[rkKey] && String(byRank[rkKey].name || "").trim()));
    if (!hasAnyName) {
      if (!showEmpty) {
        lightboxTaxonomy.hidden = true;
        if (lightboxDlg && lightboxDlg.classList) lightboxDlg.classList.remove("with-names");
        return;
      }
      const emptyBox = document.createElement("div");
      emptyBox.className = "lb-names";
      emptyBox.setAttribute("data-testid", "photo-names");
      const emptyRow = document.createElement("span");
      emptyRow.className = "rv-unnamed";
      const emptyNm = document.createElement("span");
      emptyNm.className = "nm none";
      emptyNm.textContent = "Not named yet";
      emptyRow.appendChild(emptyNm);
      emptyBox.appendChild(emptyRow);
      lightboxTaxonomy.appendChild(emptyBox);
      lightboxTaxonomy.hidden = false;
      if (lightboxDlg && lightboxDlg.classList) lightboxDlg.classList.add("with-names");
      return;
    }
    const box = document.createElement("div");
    box.className = "lb-names";
    box.setAttribute("data-testid", "photo-names");
    const spFallbackUrl = safeSameOriginUrl(tax.species_url || "");
    LB_RANKS.forEach((rkKey) => {
      const rk = byRank[rkKey] || {};
      const name = String(rk.name || "").trim();
      const row = document.createElement("span");
      row.setAttribute("data-tax-rank", rkKey);

      const lead = document.createElement("span");
      lead.className = "lead";
      const dots = name ? (tax.validated ? ["truth"] : (Array.isArray(rk.dots) ? rk.dots : [])) : [];
      dots.forEach((d) => {
        const safeD = ["truth", "ai", "players", "expert"].includes(d) ? d : "players";
        const dot = document.createElement("span");
        dot.className = `gtax-dot gtax-dot--${safeD}`;
        dot.setAttribute("role", "img");
        const lbl = LB_SOURCE_LABELS[safeD] || "Player ID";
        dot.setAttribute("aria-label", lbl);
        dot.title = lbl;
        lead.appendChild(dot);
      });
      row.appendChild(lead);

      const rkEl = document.createElement("span");
      rkEl.className = "rk";
      rkEl.textContent = rkKey;
      row.appendChild(rkEl);

      const nmEl = document.createElement("span");
      if (name) {
        nmEl.className = "nm";
        const isItalic = Boolean(rk.italic || rkKey === "genus" || rkKey === "species");
        const labelNode = document.createElement(isItalic ? "em" : "span");
        labelNode.textContent = name;
        const href = safeSameOriginUrl(rk.url || (rkKey === "species" ? spFallbackUrl : ""));
        if (href) {
          const a = document.createElement("a");
          a.className = "rv-taxon-link";
          a.href = href;
          a.target = "_blank";
          a.rel = "noopener";
          a.appendChild(labelNode);
          a.addEventListener("click", (ev) => ev.stopPropagation());
          nmEl.appendChild(a);
        } else {
          nmEl.appendChild(labelNode);
        }
      } else {
        nmEl.className = "nm none";
        nmEl.textContent = "Unknown";
      }
      row.appendChild(nmEl);

      if (name) {
        const srcKind = tax.validated ? "truth" : String(rk.source || tax.source || "");
        const idLabel = tax.validated ? "Validated ID" : (LB_SOURCE_LABELS[srcKind] || tax.source_label || "");
        if (idLabel) {
          const idl = document.createElement("span");
          const safeSrc = ["ai", "players", "expert"].includes(srcKind) ? srcKind : "";
          idl.className = "idl" + (safeSrc ? ` idl--${safeSrc}` : "");
          idl.textContent = idLabel + (!tax.validated && rk.sure != null ? ` \u00b7 ${rk.sure}%` : "");
          row.appendChild(idl);
        }
      }
      box.appendChild(row);
    });
    lightboxTaxonomy.appendChild(box);
    lightboxTaxonomy.hidden = false;
    if (lightboxDlg && lightboxDlg.classList) lightboxDlg.classList.add("with-names");
  }

  function openLightbox(sourceStageOrIndex, maybeStage) {
    const candidate = typeof sourceStageOrIndex === "number" ? maybeStage : sourceStageOrIndex;
    const st = candidate || currentStage();
    if (!st || !lightboxDlg || !lightboxImg) return;
    const large = (st.dataset && (st.dataset.cropLarge || st.dataset.cropSmall)) || "";
    lbRowId = (st.dataset && st.dataset.rowId) || currentRowId();
    lbFromReview = Boolean(reviewEl && typeof reviewEl.contains === "function" && reviewEl.contains(st)) || isReviewing();
    lightboxImg.src = large;
    lightboxImg.alt = "Beetle photo in question";
    if (lbZoom) lbZoom.reset();
    const showEmpty = Boolean(st.dataset && st.dataset.ogShowTaxonomy === "1");
    renderLightboxTaxonomy(readStageTaxonomy(st), showEmpty);
    if (large) decodeImage(large);
    toggleLightboxLightingPanel(false);
    applyFilter();
    if (!lightboxDlg.open) lightboxDlg.showModal();
  }

  function flagActiveLightboxPhoto() {
    const targetRowId = lbRowId || currentRowId();
    const fromRev = lbFromReview;
    toggleLightboxLightingPanel(false);
    if (lightboxDlg && lightboxDlg.open) lightboxDlg.close();
    openReportDialog({ rowId: targetRowId, wasReviewing: fromRev });
  }

  function openReportDialog(opts) {
    const options = opts || {};
    const rowId = options.rowId || currentRowId();
    if (!rowId || !REPORT_URL || !window.FlagRoiModal) return;
    const wasReviewing = typeof options.wasReviewing === "boolean" ? options.wasReviewing : isReviewing();
    const payload = { id: rowId };
    window.FlagRoiModal.open({
      url: REPORT_URL,
      payload,
      contentType: "form",
      includeWrongName: false,
      onSuccess: (data) => {
        if (wasReviewing || !(data && data.card)) {
          const entry = history.find((item) => item.id === String(rowId));
          if (entry) entry.flagged = true;
          if (wasReviewing && reviewEl) {
            const panel = reviewEl.querySelector(".og-panel");
            if (panel && !panel.querySelector('[data-testid="og-flagged-note"]')) {
              const panelBody = panel.querySelector(".og-panel-body");
              if (panelBody) panelBody.prepend(buildReviewFlagNote());
              else panel.prepend(buildReviewFlagNote());
            }
          }
          showToast({ title: "Photo flagged", text: "Sent to curators for review.", kind: "notice", icon: "fi-rr-flag" });
        } else {
          invalidatePrefetch();
          if (data && data.chip) updateChip(data.chip);
          mountCard(data.card, { resetLight: true });
          showToast({ title: "Photo flagged", text: "Sent to curators for review.", kind: "notice", icon: "fi-rr-flag" });
        }
      },
    });
  }

  function toggleLightingPanel(forceState) {
    const root = activeRoot();
    const panel = root ? root.querySelector("[data-og-light-panel]") : null;
    const lightBtn = root ? root.querySelector("[data-og-light-toggle]") : null;
    if (!panel || !lightBtn) return false;
    const shouldOpen = typeof forceState === "boolean" ? forceState : panel.hidden;
    panel.hidden = !shouldOpen;
    lightBtn.setAttribute("aria-expanded", shouldOpen ? "true" : "false");
    if (shouldOpen) {
      const bEl = panel.querySelector("[data-og-brightness]");
      if (bEl && typeof bEl.focus === "function") bEl.focus();
    }
    return true;
  }

  let lightPointerInside = false;
  function closeLightOnOutside(e) {
    const target = e.target;
    if (lightboxLightPanel && !lightboxLightPanel.hidden) {
      const insideLb = Boolean(
        target && (
          (typeof lightboxLightPanel.contains === "function" && lightboxLightPanel.contains(target))
          || (lightboxLightToggle && typeof lightboxLightToggle.contains === "function" && lightboxLightToggle.contains(target))
        )
      );
      if (e.type === "pointerdown") {
        lbLightPointerInside = insideLb;
        if (!insideLb) {
          lbLightDismissedOnDown = true;
          toggleLightboxLightingPanel(false);
        }
      } else {
        const wasInsideLb = lbLightPointerInside;
        lbLightPointerInside = false;
        if (wasInsideLb && !insideLb) {
          lbSkipBackdropClose = true;
        } else if (!insideLb && !wasInsideLb) {
          lbLightDismissedOnDown = true;
          toggleLightboxLightingPanel(false);
        }
      }
    } else if (e.type === "pointerdown") {
      lbLightPointerInside = false;
    }

    const root = activeRoot();
    const panel = root ? root.querySelector("[data-og-light-panel]") : null;
    if (!panel || panel.hidden) {
      lightPointerInside = false;
      return;
    }
    const lightBtn = root ? root.querySelector("[data-og-light-toggle]") : null;
    const inside = Boolean(target && (panel.contains(target) || (lightBtn && lightBtn.contains(target))));
    if (e.type === "pointerdown") {
      lightPointerInside = inside;
      if (!inside) toggleLightingPanel(false);
      return;
    }
    const wasInside = lightPointerInside;
    lightPointerInside = false;
    if (!inside && !wasInside) toggleLightingPanel(false);
  }
  if (typeof document.addEventListener === "function") {
    document.addEventListener("pointerdown", closeLightOnOutside, true);
    document.addEventListener("click", closeLightOnOutside, true);
    document.addEventListener("game:close-overlays", () => {
      toggleLightingPanel(false);
      toggleLightboxLightingPanel(false);
      if (lightboxDlg && lightboxDlg.open) closeLightbox();
    });
  }

  function isTyping(target) {
    if (!target) return false;
    const tag = target.tagName || "";
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || Boolean(target.isContentEditable);
  }

  // Exact keyboard shortcut mapping matching game_play.html
  const KEYS = {
    up: ["ArrowUp", "w"],
    down: ["ArrowDown", "s"],
    left: ["ArrowLeft", "a"],
    right: ["ArrowRight", "d"],
    next: ["Enter", " "],
    skip: ["Delete", "End", "x"],
    back: ["Backspace", "z"],
    photo: ["Home", "q", "v"],
    light: ["PageUp", "e", "l"],
    report: ["PageDown", "r"],
  };
  const isKey = (name, key) => KEYS[name].includes(key);

  // Lone Ctrl tap: toggle Back (previous round), matching game_play.html
  let ctrlAlone = false;
  document.addEventListener("keydown", (e) => {
    ctrlAlone = e.key === "Control" && !e.repeat ? true : (e.key === "Control" && ctrlAlone);
  }, true);
  document.addEventListener("keyup", (e) => {
    if (e.key !== "Control" || !ctrlAlone) return;
    ctrlAlone = false;
    if (isTyping(e.target)) return;
    if (document.querySelector("[data-overlay-open]")) return;
    if (anyDialogOpen()) return;
    if (isReviewing()) {
      exitReview();
      return;
    }
    const modePicker = document.getElementById("game-mode-picker");
    if (modePicker && modePicker.open) return;
    if (canStepBack()) openReview();
  });
  window.addEventListener("blur", () => { ctrlAlone = false; });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (lightboxDlg && lightboxDlg.open && lightboxLightPanel && !lightboxLightPanel.hidden) {
        e.preventDefault();
        toggleLightboxLightingPanel(false);
        return;
      }
      const openDialog = document.querySelector("dialog[open]");
      if (openDialog) {
        e.preventDefault();
        if (openDialog === lightboxDlg) closeLightbox();
        else openDialog.close();
        return;
      }
      if (window.GameProgressPopover && typeof window.GameProgressPopover.isOpen === "function" && window.GameProgressPopover.isOpen()) {
        e.preventDefault();
        window.GameProgressPopover.close();
        return;
      }
      const root = activeRoot();
      const lightPanel = root ? root.querySelector("[data-og-light-panel]") : null;
      if (lightPanel && !lightPanel.hidden) {
        e.preventDefault();
        toggleLightingPanel(false);
        return;
      }
      if (isReviewing()) {
        e.preventDefault();
        exitReview();
        return;
      }
      if (infoDlg && infoDlg.open) return;
      e.preventDefault();
      if (window.GameExitModal && typeof window.GameExitModal.open === "function") {
        window.GameExitModal.open({
          onConfetti: () => window.GameConfetti && window.GameConfetti.burst(),
        });
      } else {
        window.location.href = HOME_URL;
      }
      return;
    }

    if (e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return;
    if (document.querySelector("[data-overlay-open]")) return;
    if (isTyping(e.target)) return;
    if (e.target && e.target.tagName === "OPTION") return;
    if (e.key === "Backspace" && e.shiftKey) return;
    const modePicker = document.getElementById("game-mode-picker");
    if (modePicker && modePicker.open) return;

    const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;

    if (lightboxDlg && lightboxDlg.open) {
      if (isKey("light", key)) {
        e.preventDefault();
        if (!e.repeat) toggleLightboxLightingPanel();
      } else if (isKey("photo", key)) {
        e.preventDefault();
        if (!e.repeat) closeLightbox();
      } else if (isKey("report", key)) {
        e.preventDefault();
        if (!e.repeat) flagActiveLightboxPhoto();
      }
      return;
    }

    if (anyDialogOpen()) return;

    const phase = currentPhase();
    if (!phase) {
      if (isKey("back", key) && !e.repeat && canStepBack()) {
        e.preventDefault();
        openReview();
      }
      return;
    }

    // 1-6 numeric shortcuts toggle cardinal angles or pick Unclear (Submit or Enter commits)
    if (phase === "question" && e.key >= "1" && e.key <= "6") {
      const btn = card ? card.querySelector(`[data-shortcut="${e.key}"]`) : null;
      if (btn) {
        e.preventDefault();
        if (!e.repeat) selectChoice(btn.dataset.choice);
      }
      return;
    }

    const action = Object.keys(KEYS).find((name) => isKey(name, key));
    if (!action) return;

    if (
      action === "next"
      && e.target
      && e.target.closest
      && e.target.closest("[data-og-back]")
    ) {
      return;
    }

    if (phase === "question" && action === "next") {
      const targetBtn = e.target && e.target.closest ? e.target.closest("button, a") : null;
      if (
        targetBtn
        && !targetBtn.classList.contains("og-choice-btn")
        && !(typeof targetBtn.matches === "function" && targetBtn.matches("[data-testid='og-submit']"))
      ) {
        return;
      }
      if (key === " ") {
        const btns = choiceButtons();
        const focusIdx = choiceCursor >= 0
          ? choiceCursor
          : (targetBtn && targetBtn.classList.contains("og-choice-btn") ? btns.indexOf(targetBtn) : -1);
        if (focusIdx >= 0 && btns[focusIdx]) {
          e.preventDefault();
          if (!e.repeat) selectChoice(btns[focusIdx].dataset.choice);
        }
        return;
      }
      if (!selectedChoice) return;
    }

    if (phase === "review" && action === "next") {
      const targetBtn = e.target && e.target.closest ? e.target.closest("button, a") : null;
      if (targetBtn && !(typeof targetBtn.matches === "function" && targetBtn.matches("[data-og-review-return]"))) {
        return;
      }
    }

    if (phase === "result" && action === "next") {
      const targetBtn = e.target && e.target.closest ? e.target.closest("button, a") : null;
      if (targetBtn && !(typeof targetBtn.matches === "function" && targetBtn.matches("[data-og-next]"))) {
        return;
      }
    }

    e.preventDefault();

    if (action === "photo") {
      if (!e.repeat) openLightbox();
      return;
    }
    if (action === "report") {
      if (!e.repeat) openReportDialog();
      return;
    }
    if (action === "light") {
      if (!e.repeat) toggleLightingPanel();
      return;
    }

    if (phase === "review") {
      if (e.repeat) return;
      if (action === "back" || action === "next") {
        exitReview();
      }
      return;
    }

    if (phase === "question") {
      if (action === "back") {
        if (!e.repeat && canStepBack()) openReview();
        return;
      }
      if (action === "skip") {
        if (!e.repeat) submitChoice("skip", card.querySelector('[data-choice="skip"]'));
        return;
      }
      if (action === "next") {
        if (!e.repeat && selectedChoice) {
          submitChoice(selectedChoice, card.querySelector("[data-testid='og-submit']"));
        }
        return;
      }
      const cols = choiceColumns();
      const btns = choiceButtons();
      if (!btns.length) return;
      if (choiceCursor < 0) {
        const startIdx = action === "up" || action === "left" ? btns.length - 1 : 0;
        highlightChoice(startIdx);
        return;
      }
      let nextIdx = choiceCursor;
      if (action === "up") nextIdx = choiceCursor - cols;
      else if (action === "down") nextIdx = choiceCursor + cols;
      else if (action === "left") nextIdx = choiceCursor - 1;
      else if (action === "right") nextIdx = choiceCursor + 1;
      const wrapped = ((nextIdx % btns.length) + btns.length) % btns.length;
      highlightChoice(wrapped);
    } else if (phase === "result") {
      if (action === "back") {
        if (!e.repeat && canStepBack()) openReview();
        return;
      }
      if (action === "next" && !e.repeat) {
        advanceToNext(card.querySelector("[data-og-next]"));
      }
    }
  });

  // Initial zoom binding, Back button state, and high-res upgrade for server-rendered card
  bindStageZoom(card);
  syncBackButtons();
  upgradeLargeCrop();
  if (typeof document.dispatchEvent === "function" && typeof CustomEvent === "function") {
    document.dispatchEvent(new CustomEvent("game:item-shown"));
  }
})();
