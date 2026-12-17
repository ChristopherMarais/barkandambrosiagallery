(function () {
  "use strict";

  const shell = document.getElementById("og-shell");
  if (!shell) return;

  const card = document.getElementById("og-card");
  const reviewEl = document.getElementById("og-review");
  const chipEl = document.getElementById("og-chip");
  const chipText = document.getElementById("og-chip-text");
  const chipCheck = document.getElementById("og-chip-check");
  const streakEl = document.getElementById("og-streak");
  const streakNum = document.getElementById("og-streak-n");
  const levelBar = document.getElementById("og-level-bar");
  const toastsEl = document.getElementById("og-toasts");
  const reportDlg = document.getElementById("og-report-dialog");
  const reportForm = document.getElementById("og-report-form");
  const reportErr = document.getElementById("og-report-error");
  const reportSubmit = document.getElementById("og-report-submit");
  const lightboxDlg = document.getElementById("og-lightbox");
  const lightboxFrame = lightboxDlg ? lightboxDlg.querySelector("[data-og-lb-frame]") : null;
  const lightboxImg = document.getElementById("og-lightbox-img");
  const lightboxReset = lightboxDlg ? lightboxDlg.querySelector("[data-og-lb-reset]") : null;
  const infoDlg = document.getElementById("og-info-dialog");

  const NEXT_URL = shell.dataset.nextUrl;
  const ANSWER_URL = shell.dataset.answerUrl;
  const REPORT_URL = shell.dataset.reportUrl;
  const HOME_URL = shell.dataset.homeUrl;

  const MASH_GUARD_MS = 400;
  const MAX_DECODED = 16;
  const MAX_HISTORY = 50;

  let busy = false;
  let shownAt = Date.now();
  let readyAt = 0;
  let prefetched = null;
  let prefetchPromise = null;
  let prefetchGen = 0;
  let brightness = 100;
  let contrast = 100;
  let choiceCursor = -1;
  let stageZoom = null;
  let reviewStageZoom = null;
  let reviewIndex = -1;
  let savedLiveLight = null;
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

  function setLoadingState(on) {
    if (typeof window.setTabLoading === "function") {
      window.setTabLoading(Boolean(on));
    }
  }

  function setButtonSpinner(btn, on) {
    if (!btn) return;
    const existing = btn.querySelector(".og-btn-spinner");
    if (on) {
      if (!existing) {
        const sp = document.createElement("span");
        sp.className = "og-btn-spinner loading-spinner loading-spinner-sm loading-spinner-current";
        sp.setAttribute("aria-hidden", "true");
        btn.prepend(sp);
      }
      btn.disabled = true;
    } else {
      if (existing) existing.remove();
      btn.disabled = false;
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
    shell.style.setProperty("--og-photo-filter", filter);
    const root = activeRoot();
    const btn = root ? root.querySelector("[data-og-light-toggle]") : null;
    if (btn) btn.classList.toggle("is-on", brightness !== 100 || contrast !== 100);
    const bEl = root ? root.querySelector("[data-og-brightness]") : null;
    const cEl = root ? root.querySelector("[data-og-contrast]") : null;
    if (bEl && Number(bEl.value) !== brightness) bEl.value = String(brightness);
    if (cEl && Number(cEl.value) !== contrast) cEl.value = String(contrast);
  }

  function resetLighting() {
    brightness = 100;
    contrast = 100;
    applyFilter();
  }

  // Clamped pan, cursor-centered wheel zoom, double-click/tap toggle, and two-finger pinch
  function makeZoomable(frame, img, resetBtn) {
    if (!frame || !img) return null;
    let scale = 1;
    let x = 0;
    let y = 0;
    const pointers = new Map();
    let drag = null;
    let pinch = null;

    function clampPan() {
      if (scale <= 1.01) {
        x = 0;
        y = 0;
        return;
      }
      const fr = frame.getBoundingClientRect();
      const maxX = Math.max(0, (fr.width * (scale - 1)) / 2 + 24);
      const maxY = Math.max(0, (fr.height * (scale - 1)) / 2 + 24);
      x = Math.max(-maxX, Math.min(maxX, x));
      y = Math.max(-maxY, Math.min(maxY, y));
    }

    function render() {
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
      img.style.transform = `translate(${x}px, ${y}px) scale(${scale})`;
      frame.classList.add("is-zoomed");
      if (resetBtn) resetBtn.hidden = false;
    }

    function zoomAt(nextScale, clientX, clientY) {
      const clamped = Math.max(1, Math.min(5, nextScale));
      if (clamped <= 1.01) {
        scale = 1;
        x = 0;
        y = 0;
        render();
        return;
      }
      const fr = frame.getBoundingClientRect();
      const cx = clientX - (fr.left + fr.width / 2);
      const cy = clientY - (fr.top + fr.height / 2);
      const ratio = clamped / scale;
      x = cx - (cx - x) * ratio;
      y = cy - (cy - y) * ratio;
      scale = clamped;
      render();
    }

    function reset() {
      scale = 1;
      x = 0;
      y = 0;
      drag = null;
      pinch = null;
      pointers.clear();
      render();
    }

    frame.addEventListener("dblclick", (e) => {
      e.preventDefault();
      if (scale > 1.1) reset();
      else zoomAt(2.4, e.clientX, e.clientY);
    });

    frame.addEventListener("wheel", (e) => {
      e.preventDefault();
      const factor = e.deltaY < 0 ? 1.18 : 1 / 1.18;
      zoomAt(scale * factor, e.clientX, e.clientY);
    }, { passive: false });

    frame.addEventListener("pointerdown", (e) => {
      if (e.button !== 0 && e.pointerType === "mouse") return;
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
        frame.classList.add("is-dragging");
      } else if (pointers.size === 1 && scale > 1.01) {
        drag = { id: e.pointerId, ox: e.clientX - x, oy: e.clientY - y };
        frame.classList.add("is-dragging");
      }
    });

    frame.addEventListener("pointermove", (e) => {
      if (!pointers.has(e.pointerId)) return;
      pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (pinch && pointers.size === 2) {
        const pts = Array.from(pointers.values());
        const dist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y) || 1;
        const midX = (pts[0].x + pts[1].x) / 2;
        const midY = (pts[0].y + pts[1].y) / 2;
        zoomAt(pinch.scale * (dist / pinch.dist), midX, midY);
      } else if (drag && drag.id === e.pointerId) {
        x = e.clientX - drag.ox;
        y = e.clientY - drag.oy;
        render();
      }
    });

    function endPointer(e) {
      pointers.delete(e.pointerId);
      if (pointers.size < 2) pinch = null;
      if (drag && drag.id === e.pointerId) drag = null;
      if (!drag && !pinch) frame.classList.remove("is-dragging");
    }
    frame.addEventListener("pointerup", endPointer);
    frame.addEventListener("pointercancel", endPointer);
    if (resetBtn) resetBtn.addEventListener("click", reset);

    return { reset };
  }

  const lbZoom = makeZoomable(lightboxFrame, lightboxImg, lightboxReset);

  function bindStageZoom(root) {
    const targetRoot = root || activeRoot();
    const st = targetRoot ? targetRoot.querySelector(".og-stage") : null;
    const zoom = st
      ? makeZoomable(
        st.querySelector("[data-og-frame]"),
        st.querySelector("[data-og-img]"),
        st.querySelector("[data-og-zoom-reset]")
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

  function preloadQuestionImages(q) {
    if (!q) return;
    if (q.crop_small) decodeImage(q.crop_small);
    if (q.crop_large) decodeImage(q.crop_large);
  }

  function updateChip(chip) {
    if (!chip) return;
    if (chipText) chipText.textContent = `${chip.today} today · goal ${chip.goal}`;
    if (chipEl) chipEl.classList.toggle("is-lit", Boolean(chip.goal_met));
    if (chipCheck) chipCheck.hidden = !chip.goal_met;
    if (streakEl && streakNum) {
      const n = Number(chip.streak) || 0;
      streakNum.textContent = String(n);
      streakEl.hidden = n <= 0;
      streakEl.className = "og-streak" + (chip.streak_step ? ` scale-${chip.streak_step}` : "");
    }
    if (levelBar && typeof chip.level_progress === "number") {
      const pct = Math.max(0, Math.min(100, Math.round(chip.level_progress * 100)));
      levelBar.style.width = `${pct}%`;
      const track = levelBar.parentElement;
      if (track) track.setAttribute("aria-valuenow", String(pct));
    }
  }

  function showToast(ev) {
    if (!toastsEl || !ev) return;
    const el = document.createElement("div");
    const isReward = ["level", "goal", "milestone", "badge", "proposals", "rank"].includes(ev.kind);
    el.className = "og-toast" + (isReward ? " is-reward" : "");
    const body = document.createElement("div");
    body.className = "og-toast-body";
    const title = document.createElement("div");
    title.className = "og-toast-title";
    title.textContent = ev.title || "Update";
    body.appendChild(title);
    if (ev.text) {
      const text = document.createElement("div");
      text.className = "og-toast-text";
      text.textContent = ev.text;
      body.appendChild(text);
    }
    el.appendChild(body);
    toastsEl.appendChild(el);
    requestAnimationFrame(() => el.classList.add("is-shown"));
    setTimeout(() => {
      el.classList.remove("is-shown");
      setTimeout(() => el.remove(), 250);
    }, 3600);
  }

  function showInlineError(msg) {
    const err = card ? card.querySelector("[data-og-error]") : null;
    if (!err) return;
    err.textContent = msg;
    err.hidden = !msg;
  }

  function mountCard(html, opts) {
    if (!card) return;
    const resetLight = !opts || opts.resetLight !== false;
    card.innerHTML = html;
    choiceCursor = -1;
    bindStageZoom(card);
    if (resetLight) resetLighting();
    else applyFilter();
    shownAt = Date.now();
    readyAt = livePhase() === "result" ? performance.now() + MASH_GUARD_MS : 0;
    syncBackButtons();
    upgradeLargeCrop();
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

  function buildReviewBar(idx, total) {
    const bar = document.createElement("div");
    bar.className = "og-review-bar";
    bar.dataset.testid = "og-review-bar";

    const badge = document.createElement("span");
    badge.className = "og-review-badge";
    const icon = document.createElement("i");
    icon.className = "fi fi-rr-time-past";
    icon.setAttribute("aria-hidden", "true");
    const text = document.createElement("span");
    text.textContent = "Previous photo";
    badge.append(icon, text);

    const pos = document.createElement("span");
    pos.className = "og-review-pos";
    pos.dataset.testid = "og-review-pos";
    pos.textContent = `${idx + 1} of ${total}`;
    if (total <= 1) pos.hidden = true;

    bar.append(badge, pos);
    return bar;
  }

  function buildReviewFoot(idx, total) {
    const foot = document.createElement("div");
    foot.className = "og-panel-foot og-panel-foot-review";
    foot.dataset.testid = "og-review-foot";

    const nav = document.createElement("div");
    nav.className = "og-review-nav";
    nav.dataset.testid = "og-review-nav";
    if (total <= 1) nav.hidden = true;

    const prevBtn = document.createElement("button");
    prevBtn.type = "button";
    prevBtn.className = "btn-secondary og-review-prev";
    prevBtn.dataset.ogReviewPrev = "";
    prevBtn.dataset.testid = "og-review-prev";
    prevBtn.title = "Older photo (B or Left)";
    prevBtn.setAttribute("aria-label", "Previous answered photo");
    const atOldest = idx <= 0;
    prevBtn.disabled = atOldest;
    prevBtn.setAttribute("aria-disabled", atOldest ? "true" : "false");
    const prevIcon = document.createElement("i");
    prevIcon.className = "fi fi-rr-angle-left";
    prevIcon.setAttribute("aria-hidden", "true");
    const prevSpan = document.createElement("span");
    prevSpan.textContent = "Previous";
    prevBtn.append(prevIcon, prevSpan);

    const nextBtn = document.createElement("button");
    nextBtn.type = "button";
    nextBtn.className = "btn-secondary og-review-next";
    nextBtn.dataset.ogReviewNext = "";
    nextBtn.dataset.testid = "og-review-next";
    nextBtn.title = "Newer photo (Right)";
    nextBtn.setAttribute("aria-label", "Next answered photo");
    const nextSpan = document.createElement("span");
    nextSpan.textContent = "Next";
    const nextIcon = document.createElement("i");
    nextIcon.className = "fi fi-rr-angle-right";
    nextIcon.setAttribute("aria-hidden", "true");
    nextBtn.append(nextSpan, nextIcon);

    nav.append(prevBtn, nextBtn);

    const returnBtn = document.createElement("button");
    returnBtn.type = "button";
    returnBtn.className = "btn-primary og-review-return";
    returnBtn.dataset.ogReviewReturn = "";
    returnBtn.dataset.testid = "og-review-return";
    const returnSpan = document.createElement("span");
    returnSpan.textContent = "Return to current";
    returnBtn.append(returnSpan);

    foot.append(nav, returnBtn);
    return foot;
  }

  function renderReviewEntry(idx, focusTarget) {
    if (!reviewEl || !card) return;
    const total = reviewableLength();
    if (total <= 0) return;

    const clamped = Math.max(0, Math.min(total - 1, idx));
    const entry = history[clamped];
    if (!entry) return;

    if (!isReviewing()) {
      toggleLightingPanel(false);
      savedLiveLight = { brightness, contrast };
    }

    reviewIndex = clamped;
    reviewEl.innerHTML = entry.card;

    const st = reviewEl.querySelector(".og-stage");
    if (st) {
      st.dataset.ogPhase = "review";
      const lightPanel = st.querySelector("#og-light-panel");
      if (lightPanel) lightPanel.id = "og-review-light-panel";
      const lightToggle = st.querySelector("[data-og-light-toggle]");
      if (lightToggle) lightToggle.setAttribute("aria-controls", "og-review-light-panel");
      st.querySelectorAll("[autofocus]").forEach((el) => el.removeAttribute("autofocus"));

      const panel = st.querySelector(".og-panel");
      if (panel) {
        const bar = buildReviewBar(clamped, total);
        panel.prepend(bar);
        if (entry.flagged) {
          bar.after(buildReviewFlagNote());
        }
        const oldFoot = panel.querySelector(".og-panel-foot");
        const newFoot = buildReviewFoot(clamped, total);
        if (oldFoot) oldFoot.replaceWith(newFoot);
        else panel.append(newFoot);
      }
    }

    card.hidden = true;
    reviewEl.hidden = false;
    bindStageZoom(reviewEl);
    resetLighting();
    upgradeLargeCrop();

    const prevBtn = reviewEl.querySelector("[data-og-review-prev]");
    const nextBtn = reviewEl.querySelector("[data-og-review-next]");
    const returnBtn = reviewEl.querySelector("[data-og-review-return]");
    if (focusTarget === "prev" && prevBtn && !prevBtn.disabled) {
      prevBtn.focus();
    } else if (focusTarget === "next" && nextBtn && !nextBtn.closest("[hidden]")) {
      nextBtn.focus();
    } else if (returnBtn) {
      returnBtn.focus();
    }
  }

  function openReview(idx, focusTarget) {
    if (busy || !reviewEl || !card) return;
    const total = reviewableLength();
    if (total <= 0) return;
    const targetIdx = typeof idx === "number" ? idx : total - 1;
    renderReviewEntry(targetIdx, focusTarget);
  }

  function stepReview(delta, focusTarget) {
    if (!isReviewing()) return;
    const total = reviewableLength();
    const nextIdx = reviewIndex + delta;
    if (nextIdx >= total) {
      exitReview();
      return;
    }
    if (nextIdx < 0) return;
    renderReviewEntry(nextIdx, focusTarget);
  }

  function exitReview() {
    if (!isReviewing()) return false;
    reviewIndex = -1;
    reviewStageZoom = null;
    if (reviewEl) {
      reviewEl.innerHTML = "";
      reviewEl.hidden = true;
    }
    if (card) card.hidden = false;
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

  async function postJson(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": csrfToken(),
      },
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
    prefetchPromise = postJson(NEXT_URL, {})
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

    busy = true;
    syncBackButtons();
    card.setAttribute("aria-busy", "true");
    setLoadingState(true);
    setButtonSpinner(triggerBtn, true);
    showInlineError("");
    const seconds = Math.max(0, Math.round((Date.now() - shownAt) / 1000));

    try {
      const res = await postJson(ANSWER_URL, { id: rowId, choice, seconds });
      if (!res.ok) {
        showInlineError((res.data && res.data.error) || "Could not record your answer. Please try again.");
        return;
      }
      if (res.data.chip) updateChip(res.data.chip);
      if (Array.isArray(res.data.events)) {
        res.data.events.forEach(showToast);
      }
      if (res.data.skipped && res.data.skipped_card && res.data.result) {
        recordHistory({ card: res.data.skipped_card, result: res.data.result });
      } else if (!res.data.skipped && res.data.card && res.data.result) {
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
      showInlineError("Network error while saving your answer. Please try again.");
    } finally {
      busy = false;
      setLoadingState(false);
      setButtonSpinner(triggerBtn, false);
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

    busy = true;
    syncBackButtons();
    card.setAttribute("aria-busy", "true");
    setLoadingState(true);
    setButtonSpinner(triggerBtn, true);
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
      }
    } finally {
      busy = false;
      setLoadingState(false);
      setButtonSpinner(triggerBtn, false);
      card.removeAttribute("aria-busy");
      syncBackButtons();
    }
  }

  // Click delegation inside the live stage card
  if (card) {
    card.addEventListener("click", (e) => {
      const backBtn = e.target.closest("[data-og-back]");
      if (backBtn) {
        if (canStepBack()) openReview(reviewableLength() - 1);
        return;
      }
      const choiceBtn = e.target.closest("[data-choice]");
      if (choiceBtn) {
        submitChoice(choiceBtn.dataset.choice, choiceBtn);
        return;
      }
      const nextBtn = e.target.closest("[data-og-next]");
      if (nextBtn) {
        advanceToNext(nextBtn);
        return;
      }
      if (e.target.closest("[data-og-expand]")) {
        openLightbox();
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
      if (e.target.closest("[data-og-review-prev]")) {
        stepReview(-1, "prev");
        return;
      }
      if (e.target.closest("[data-og-review-next]")) {
        stepReview(1, "next");
        return;
      }
      if (e.target.closest("[data-og-review-return]")) {
        exitReview();
        return;
      }
      if (e.target.closest("[data-og-expand]")) {
        openLightbox();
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

  // Flag photo dialog
  if (reportDlg && reportForm) {
    reportDlg.addEventListener("click", (e) => {
      if (e.target === reportDlg || e.target.closest("[data-og-report-close]")) {
        reportDlg.close();
      }
    });
    reportForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const rowId = currentRowId();
      if (!rowId) return;
      const wasReviewing = isReviewing();
      const fd = new FormData(reportForm);
      const reason = String(fd.get("reason") || "");
      const note = String(fd.get("note") || "");
      setButtonSpinner(reportSubmit, true);
      if (reportErr) {
        reportErr.textContent = "";
        reportErr.hidden = true;
      }
      try {
        const res = await postJson(REPORT_URL, { id: rowId, reason, note });
        if (!res.ok) {
          if (reportErr) {
            reportErr.textContent = (res.data && res.data.error) || "Could not flag this photo.";
            reportErr.hidden = false;
          }
          return;
        }
        reportDlg.close();
        if (wasReviewing || !res.data.card) {
          const entry = history.find((item) => item.id === String(rowId));
          if (entry) entry.flagged = true;
          if (wasReviewing && reviewEl) {
            const panel = reviewEl.querySelector(".og-panel");
            if (panel && !panel.querySelector('[data-testid="og-flagged-note"]')) {
              const bar = panel.querySelector(".og-review-bar");
              if (bar) bar.after(buildReviewFlagNote());
              else panel.prepend(buildReviewFlagNote());
            }
          }
          showToast({ title: "Photo flagged", text: "Sent to curators for review.", kind: "info" });
        } else {
          invalidatePrefetch();
          if (res.data.chip) updateChip(res.data.chip);
          mountCard(res.data.card, { resetLight: true });
        }
      } finally {
        setButtonSpinner(reportSubmit, false);
      }
    });
  }

  // Lightbox modal
  if (lightboxDlg && lightboxImg) {
    lightboxDlg.addEventListener("click", (e) => {
      if (e.target === lightboxDlg || e.target.closest("[data-og-lightbox-close]")) {
        lightboxDlg.close();
      }
    });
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
    const cols = getComputedStyle(grid).gridTemplateColumns.trim().split(/\s+/).filter(Boolean).length;
    return Math.max(1, cols);
  }

  function openLightbox() {
    const st = currentStage();
    if (!st || !lightboxDlg || !lightboxImg) return;
    lightboxImg.src = st.dataset.cropLarge || st.dataset.cropSmall || "";
    if (lbZoom) lbZoom.reset();
    if (!lightboxDlg.open) lightboxDlg.showModal();
  }

  function openReportDialog() {
    if (!reportDlg || !reportForm) return;
    reportForm.reset();
    if (reportErr) {
      reportErr.textContent = "";
      reportErr.hidden = true;
    }
    if (!reportDlg.open) reportDlg.showModal();
  }

  function toggleLightingPanel(forceState) {
    const root = activeRoot();
    const panel = root ? root.querySelector("[data-og-light-panel]") : null;
    const lightBtn = root ? root.querySelector("[data-og-light-toggle]") : null;
    if (!panel || !lightBtn) return false;
    const shouldOpen = typeof forceState === "boolean" ? forceState : panel.hidden;
    panel.hidden = !shouldOpen;
    lightBtn.setAttribute("aria-expanded", shouldOpen ? "true" : "false");
    return true;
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
    skip: ["Backspace", "Delete", "End", "x"],
    back: ["b", "z"],
    photo: ["Home", "q", "v"],
    light: ["PageUp", "e", "l"],
    report: ["PageDown", "r"],
  };
  const isKey = (name, key) => KEYS[name].includes(key);

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      const openDialog = document.querySelector("dialog[open]");
      if (openDialog) {
        e.preventDefault();
        openDialog.close();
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
        window.GameExitModal.open({});
      } else {
        window.location.href = HOME_URL;
      }
      return;
    }

    if (e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return;
    if (isTyping(e.target)) return;
    const modePicker = document.getElementById("game-mode-picker");
    if (modePicker && modePicker.open) return;

    const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;

    if (lightboxDlg && lightboxDlg.open) {
      if (isKey("photo", key)) {
        e.preventDefault();
        if (!e.repeat) lightboxDlg.close();
      } else if (isKey("report", key)) {
        e.preventDefault();
        if (!e.repeat) {
          lightboxDlg.close();
          openReportDialog();
        }
      }
      return;
    }

    if (anyDialogOpen()) return;

    const phase = currentPhase();
    if (!phase) {
      if (isKey("back", key) && !e.repeat && canStepBack()) {
        e.preventDefault();
        openReview(reviewableLength() - 1);
      }
      return;
    }

    // Direct 1-8 numeric shortcuts on question phase
    if (phase === "question" && e.key >= "1" && e.key <= "8") {
      const btn = card ? card.querySelector(`[data-shortcut="${e.key}"]`) : null;
      if (btn) {
        e.preventDefault();
        if (!e.repeat) submitChoice(btn.dataset.choice, btn);
      }
      return;
    }

    const action = Object.keys(KEYS).find((name) => isKey(name, key));
    if (!action) return;

    if (phase === "question" && action === "next" && choiceCursor < 0) {
      return;
    }
    if (
      action === "next"
      && e.target
      && e.target.closest
      && e.target.closest("[data-og-back], [data-og-review-prev], [data-og-review-next]")
    ) {
      return;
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
      if (action === "left") {
        stepReview(-1);
      } else if (action === "right") {
        stepReview(1);
      } else if (action === "back") {
        if (reviewIndex > 0) stepReview(-1);
        else if (reviewableLength() === 1) exitReview();
      } else if (action === "next") {
        exitReview();
      }
      return;
    }

    if (phase === "question") {
      if (action === "back") {
        if (!e.repeat && canStepBack()) openReview(reviewableLength() - 1);
        return;
      }
      if (action === "skip") {
        if (!e.repeat) submitChoice("skip", card.querySelector('[data-choice="skip"]'));
        return;
      }
      if (action === "next") {
        if (!e.repeat && choiceCursor >= 0) {
          const btns = choiceButtons();
          if (btns[choiceCursor]) submitChoice(btns[choiceCursor].dataset.choice, btns[choiceCursor]);
        }
        return;
      }
      const cols = choiceColumns();
      const btns = choiceButtons();
      if (!btns.length) return;
      if (choiceCursor < 0) {
        highlightChoice(action === "up" || action === "left" ? btns.length - 1 : 0);
        return;
      }
      if (action === "up") highlightChoice(choiceCursor - cols);
      else if (action === "down") highlightChoice(choiceCursor + cols);
      else if (action === "left") highlightChoice(choiceCursor - 1);
      else if (action === "right") highlightChoice(choiceCursor + 1);
    } else if (phase === "result") {
      if (action === "back") {
        if (!e.repeat && canStepBack()) openReview(reviewableLength() - 1);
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
})();
