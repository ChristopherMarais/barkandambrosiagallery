/* Unified dismissible notification popups across all 4 game shells:
   game_play.html, orient_game.html, morph_game.html, and fact_game.html. */
(function () {
  "use strict";

  var DEFAULT_DURATION_MS = 4500;
  var EXIT_ANIMATION_MS = 240;
  var DEFAULT_STAGGER_MS = 140;
  var MIN_RESUME_MS = 1200;
  var HEX_COLOR_RE = /^#[0-9a-fA-F]{3,8}$/;
  var ICON_CLASS_RE = /^fi-[a-z0-9-]+$/i;

  var DEFAULT_ICONS = {
    level: "fi-rr-egg",
    badge: "fi-rr-medal",
    goal: "fi-rr-bullseye",
    milestone: "fi-rr-trophy",
    combo: "fi-rr-bolt",
    rank: "fi-rr-unlock",
    proposals: "fi-rr-badge-check",
    lock: "fi-rr-lock",
    report: "fi-rr-flag",
    info: "fi-rr-info",
    notice: "fi-rr-info",
  };

  var CONTAINER_IDS = ["game-popups", "toasts", "og-toasts", "mg-toasts", "fg-toasts"];
  var activePopups = [];

  function prefersReducedMotion() {
    return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  function resolveContainer(optContainer) {
    var el = null;
    if (optContainer && optContainer.nodeType === 1) {
      el = optContainer;
    } else if (typeof optContainer === "string" && optContainer) {
      el = document.getElementById(optContainer);
    }
    if (!el) {
      for (var i = 0; i < CONTAINER_IDS.length; i++) {
        el = document.getElementById(CONTAINER_IDS[i]);
        if (el) break;
      }
    }
    if (!el && document.body) {
      el = document.createElement("div");
      el.id = "game-popups";
      el.setAttribute("aria-live", "polite");
      el.setAttribute("aria-atomic", "false");
      document.body.appendChild(el);
    }
    if (el && !el.classList.contains("gp-popups")) {
      el.classList.add("gp-popups");
    }
    return el;
  }

  function sanitizeKind(raw) {
    var cleaned = String(raw || "notice").toLowerCase().replace(/[^a-z0-9_-]/g, "");
    return cleaned || "notice";
  }

  function resolveIcon(ev, kind) {
    if (ev && ev.icon) {
      var trimmed = String(ev.icon).trim();
      if (ICON_CLASS_RE.test(trimmed)) {
        return trimmed;
      }
    }
    return DEFAULT_ICONS[kind] || "fi-rr-info";
  }

  function removeActive(entry) {
    var idx = activePopups.indexOf(entry);
    if (idx !== -1) {
      activePopups.splice(idx, 1);
    }
  }

  function show(ev, opts) {
    if (!ev) return null;
    var titleText = ev.title ? String(ev.title) : "";
    var bodyText = ev.text ? String(ev.text) : "";
    if (!titleText && !bodyText) return null;

    var options = opts || {};
    var container = resolveContainer(options.container);
    if (!container) return null;

    var kind = sanitizeKind(ev.kind);
    var box = document.createElement("div");
    box.className = "gp-popup gp-popup-" + kind;
    box.setAttribute("role", "status");
    box.setAttribute("data-popup-kind", kind);
    box.setAttribute("title", "Click to dismiss");

    if (kind === "level") {
      box.setAttribute("data-testid", "level-pop");
    } else if (kind === "badge") {
      box.setAttribute("data-testid", "badge-pop");
    }

    var colour = ev.colour ? String(ev.colour).trim() : "";
    if (colour && HEX_COLOR_RE.test(colour)) {
      box.style.setProperty("--gp-accent", colour);
      box.setAttribute("data-accent", "1");
    }

    var iconClass = resolveIcon(ev, kind);
    if (iconClass) {
      var icon = document.createElement("i");
      icon.className = "fi " + iconClass + " gp-popup-icon";
      icon.setAttribute("aria-hidden", "true");
      box.appendChild(icon);
    }

    var body = document.createElement("div");
    body.className = "gp-popup-body";

    var title = document.createElement("div");
    title.className = "gp-popup-title";
    title.textContent = titleText || "Update";
    body.appendChild(title);

    if (bodyText) {
      var text = document.createElement("div");
      text.className = "gp-popup-text";
      text.textContent = bodyText;
      body.appendChild(text);
    }
    box.appendChild(body);

    var closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "gp-popup-close";
    closeBtn.setAttribute("aria-label", "Dismiss");
    var closeIcon = document.createElement("i");
    closeIcon.className = "fi fi-rr-cross-small";
    closeIcon.setAttribute("aria-hidden", "true");
    closeBtn.appendChild(closeIcon);
    box.appendChild(closeBtn);

    var duration = (options.duration === 0 || options.duration === false)
      ? 0
      : (typeof options.duration === "number" && options.duration > 0 ? options.duration : DEFAULT_DURATION_MS);
    var delay = typeof options.delay === "number" && options.delay > 0 ? options.delay : 0;

    var dismissed = false;
    var finalized = false;
    var delayTimer = null;
    var autoTimer = null;
    var removeTimer = null;
    var shownAt = 0;
    var remaining = duration;

    function clearTimers() {
      if (delayTimer !== null) {
        clearTimeout(delayTimer);
        delayTimer = null;
      }
      if (autoTimer !== null) {
        clearTimeout(autoTimer);
        autoTimer = null;
      }
      if (removeTimer !== null) {
        clearTimeout(removeTimer);
        removeTimer = null;
      }
    }

    var entry = { el: box, dismiss: null };

    function finalize() {
      if (finalized) return;
      finalized = true;
      clearTimers();
      removeActive(entry);
      if (box.parentNode) {
        box.parentNode.removeChild(box);
      }
      if (typeof options.onDismiss === "function") {
        try {
          options.onDismiss(ev, box);
        } catch (_err) {
          /* ignore listener errors */
        }
      }
    }

    function dismiss(immediate) {
      if (dismissed) return;
      dismissed = true;
      if (delayTimer !== null) {
        clearTimeout(delayTimer);
        delayTimer = null;
      }
      if (autoTimer !== null) {
        clearTimeout(autoTimer);
        autoTimer = null;
      }
      box.classList.remove("gp-popup-in");
      if (immediate || !box.parentNode || prefersReducedMotion()) {
        finalize();
      } else {
        removeTimer = setTimeout(finalize, EXIT_ANIMATION_MS);
      }
    }

    entry.dismiss = dismiss;
    activePopups.push(entry);

    function scheduleAuto(ms) {
      if (!duration || dismissed) return;
      if (autoTimer !== null) {
        clearTimeout(autoTimer);
      }
      shownAt = Date.now();
      remaining = ms;
      autoTimer = setTimeout(function () {
        autoTimer = null;
        dismiss(false);
      }, ms);
    }

    function pauseAuto() {
      if (dismissed || autoTimer === null) return;
      clearTimeout(autoTimer);
      autoTimer = null;
      remaining = Math.max(MIN_RESUME_MS, remaining - (Date.now() - shownAt));
    }

    function resumeAuto() {
      if (dismissed || autoTimer !== null || !duration) return;
      scheduleAuto(remaining);
    }

    closeBtn.addEventListener("click", function (e) {
      e.stopPropagation();
      dismiss(false);
    });

    box.addEventListener("click", function (e) {
      e.stopPropagation();
      dismiss(false);
    });

    box.addEventListener("mouseenter", pauseAuto);
    box.addEventListener("mouseleave", resumeAuto);
    box.addEventListener("focusin", pauseAuto);
    box.addEventListener("focusout", resumeAuto);

    function mount() {
      delayTimer = null;
      if (dismissed) return;
      container.appendChild(box);
      if (prefersReducedMotion()) {
        box.classList.add("gp-popup-in");
      } else {
        requestAnimationFrame(function () {
          if (!dismissed) {
            box.classList.add("gp-popup-in");
          }
        });
      }
      if (typeof options.onShow === "function") {
        try {
          options.onShow(ev, box);
        } catch (_err) {
          /* ignore listener errors */
        }
      }
      if (duration) {
        scheduleAuto(duration);
      }
    }

    if (delay > 0) {
      delayTimer = setTimeout(mount, delay);
    } else {
      mount();
    }

    return entry;
  }

  function showAll(events, opts) {
    if (!Array.isArray(events) || !events.length) return [];
    var base = opts || {};
    var stagger = typeof base.stagger === "number" && base.stagger >= 0 ? base.stagger : DEFAULT_STAGGER_MS;
    var baseDelay = typeof base.delay === "number" && base.delay > 0 ? base.delay : 0;
    var handles = [];
    for (var i = 0; i < events.length; i++) {
      var handle = show(events[i], {
        container: base.container,
        duration: base.duration,
        delay: baseDelay + i * stagger,
        onShow: base.onShow,
        onDismiss: base.onDismiss,
      });
      if (handle) handles.push(handle);
    }
    return handles;
  }

  function dismissAll() {
    var snapshot = activePopups.slice();
    for (var i = 0; i < snapshot.length; i++) {
      if (snapshot[i] && typeof snapshot[i].dismiss === "function") {
        snapshot[i].dismiss(false);
      }
    }
  }

  window.GamePopups = {
    show: show,
    showAll: showAll,
    dismissAll: dismissAll,
  };
})();
