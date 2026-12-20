/*
 * Shared confetti controller for all Beetle Detective game modes (Classic, Orientation, Morphology, Fact Check).
 * Reuses the exact Classic beetle-silhouette engine (beetle_confetti.js), palettes, log-scaled point sizing,
 * reduced-motion guard, high z-index above full-viewport game shells and modal <dialog> elements, and clean
 * canvas lifecycle cleanup.
 *
 * Exposes window.GameConfetti (and window.gameConfetti alias):
 *   - GameConfetti.burst(opts)             fire a confetti burst (default: validated green beetles at full size)
 *   - GameConfetti.celebrateForPoints(opts) fire confetti when points > 0 using Classic log-scaled sizing
 *   - GameConfetti.forEvent(event)         fire Classic celebration confetti for level, badge, and goal events
 *   - GameConfetti.forEvents(events)       fire confetti for each celebratory event in a list
 *   - GameConfetti.sizeForPoints(pts, full) exact Classic confetti_size(points) log scale (0.2 to 1.0)
 *   - GameConfetti.prepareCanvas(canvas)   apply high z-index and top-layer promotion above open <dialog>
 *   - GameConfetti.prefersReducedMotion()  live prefers-reduced-motion check
 *   - GameConfetti.cleanup()               clear and remove managed canvas immediately
 */
(function () {
  "use strict";

  var Z_INDEX = 120;
  var CANVAS_ID = "game-confetti-canvas";
  var SMALLEST_BURST = 0.2;
  var POP_SIZE = 0.3;
  var DEFAULT_FULL_POINTS = 45;
  var REGULAR_CLEANUP_MS = 2800;
  var LEVEL_CLEANUP_MS = 4000;

  var managedCanvas = null;
  var cleanupTimer = null;
  var cleanupAt = 0;

  function prefersReducedMotion() {
    return Boolean(
      window.matchMedia &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    );
  }

  function sizeForPoints(points, fullPoints) {
    var pts = Number(points);
    var full = Number(fullPoints) > 0 ? Number(fullPoints) : DEFAULT_FULL_POINTS;
    if (!isFinite(pts) || pts <= 0) {
      return SMALLEST_BURST;
    }
    var raw = Math.log1p(pts) / Math.log1p(full);
    var clamped = Math.min(1, Math.max(SMALLEST_BURST, raw));
    return Math.round(clamped * 100) / 100;
  }

  function styleCanvas(canvas) {
    canvas.style.display = "block";
    canvas.style.position = "fixed";
    canvas.style.inset = "0";
    canvas.style.width = "100%";
    canvas.style.height = "100%";
    canvas.style.maxWidth = "none";
    canvas.style.maxHeight = "none";
    canvas.style.overflow = "visible";
    canvas.style.margin = "0";
    canvas.style.padding = "0";
    canvas.style.border = "0";
    canvas.style.background = "transparent";
    canvas.style.pointerEvents = "none";
    canvas.style.zIndex = String(Z_INDEX);
  }

  function hasOpenDialog() {
    return Boolean(document.querySelector && document.querySelector("dialog[open]"));
  }

  function hidePopoverSafe(canvas) {
    if (!canvas) return;
    if (canvas.getAttribute("popover") === "manual") {
      try {
        if (typeof canvas.hidePopover === "function" && (!canvas.matches || canvas.matches(":popover-open"))) {
          canvas.hidePopover();
        }
      } catch (_err) {
        /* ignore browsers without popover support */
      }
      canvas.removeAttribute("popover");
    }
  }

  function prepareCanvas(canvas) {
    if (!canvas) return null;
    styleCanvas(canvas);
    if (typeof canvas.showPopover === "function") {
      if (hasOpenDialog()) {
        try {
          if (canvas.getAttribute("popover") !== "manual") {
            canvas.setAttribute("popover", "manual");
          }
          if (canvas.matches && canvas.matches(":popover-open")) {
            canvas.hidePopover();
          }
          canvas.showPopover();
          if (canvas.matches && !canvas.matches(":popover-open")) {
            canvas.removeAttribute("popover");
          }
        } catch (_err) {
          /* fall back to fixed z-index and never leave popover attribute hiding the canvas */
          canvas.removeAttribute("popover");
        }
      } else {
        hidePopoverSafe(canvas);
      }
    }
    return canvas;
  }

  function resolveCanvas(explicitCanvas) {
    if (explicitCanvas && explicitCanvas.getContext) {
      return prepareCanvas(explicitCanvas);
    }
    var existing = document.getElementById("confetti");
    if (existing && existing.getContext) {
      return prepareCanvas(existing);
    }
    if (!managedCanvas || !managedCanvas.isConnected) {
      managedCanvas = document.getElementById(CANVAS_ID);
      if (!managedCanvas) {
        managedCanvas = document.createElement("canvas");
        managedCanvas.id = CANVAS_ID;
        managedCanvas.setAttribute("aria-hidden", "true");
        managedCanvas.dataset.gameConfettiManaged = "1";
        styleCanvas(managedCanvas);
        if (document.body) {
          document.body.appendChild(managedCanvas);
        }
      }
    }
    return prepareCanvas(managedCanvas);
  }

  function cleanupCanvas(canvas) {
    if (!canvas) return;
    try {
      var ctx = canvas.getContext && canvas.getContext("2d");
      if (ctx) {
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.clearRect(0, 0, canvas.width, canvas.height);
      }
    } catch (_err) {
      /* ignore context errors */
    }
    hidePopoverSafe(canvas);
    if (canvas.dataset && canvas.dataset.gameConfettiManaged === "1" && canvas.parentNode) {
      canvas.parentNode.removeChild(canvas);
      if (managedCanvas === canvas) {
        managedCanvas = null;
      }
    }
  }

  function isCanvasRunning(canvas) {
    return Boolean(
      canvas &&
      typeof window.beetleConfetti === "function" &&
      typeof window.beetleConfetti.isRunning === "function" &&
      window.beetleConfetti.isRunning(canvas)
    );
  }

  function scheduleCleanup(canvas, delayMs) {
    var targetAt = Date.now() + Math.max(REGULAR_CLEANUP_MS, Number(delayMs) || REGULAR_CLEANUP_MS);
    if (targetAt > cleanupAt) {
      cleanupAt = targetAt;
    }
    if (cleanupTimer) {
      clearTimeout(cleanupTimer);
    }
    function runCleanup() {
      cleanupTimer = null;
      if (isCanvasRunning(canvas)) {
        cleanupAt = Date.now() + 500;
        cleanupTimer = setTimeout(runCleanup, 500);
        return;
      }
      cleanupAt = 0;
      cleanupCanvas(canvas);
    }
    cleanupTimer = setTimeout(runCleanup, Math.max(0, cleanupAt - Date.now()));
  }

  function cleanup() {
    if (cleanupTimer) {
      clearTimeout(cleanupTimer);
      cleanupTimer = null;
    }
    cleanupAt = 0;
    if (managedCanvas) {
      cleanupCanvas(managedCanvas);
    }
    var staticCanvas = document.getElementById("confetti");
    if (staticCanvas) {
      hidePopoverSafe(staticCanvas);
    }
  }

  function normalizeOptions(opts, sizeArg, colourArg) {
    if (typeof opts === "string") {
      return {
        kind: opts,
        size: sizeArg !== undefined ? sizeArg : 1,
        colour: colourArg !== undefined ? colourArg : null,
        accent: null,
      };
    }
    if (!opts || typeof opts !== "object") {
      return { kind: "validated", size: 1, accent: null, colour: "green" };
    }
    if (opts.points !== undefined && opts.kind === undefined) {
      var pts = Number(opts.points);
      if (!isFinite(pts) || pts <= 0) {
        return null;
      }
      var sz = opts.size !== undefined && opts.size !== null ? Number(opts.size) : sizeForPoints(pts, opts.fullPoints);
      var verified = opts.verified !== false;
      var complete = opts.complete !== false;
      var kind;
      var colour;
      if (verified) {
        kind = complete ? "validated" : (sz <= POP_SIZE ? "pop" : "partial");
        colour = opts.colour || "green";
      } else if (opts.ai && opts.players) {
        kind = "ai_players";
        colour = opts.colour || "blue purple";
      } else if (opts.ai) {
        kind = "ai";
        colour = opts.colour || "blue";
      } else if (opts.players) {
        kind = sz <= POP_SIZE ? "pop" : "players";
        colour = opts.colour || "purple";
      } else {
        kind = sz <= POP_SIZE ? "pop" : "partial";
        colour = opts.colour || "grey";
      }
      return {
        kind: kind,
        size: sz,
        accent: opts.accent || null,
        colour: colour,
        canvas: opts.canvas || null,
      };
    }
    return {
      kind: opts.kind || "validated",
      size: opts.size !== undefined && opts.size !== null ? Number(opts.size) : 1,
      accent: opts.accent || null,
      colour: opts.colour || null,
      canvas: opts.canvas || null,
    };
  }

  function burst(opts, sizeArg, colourArg) {
    if (prefersReducedMotion()) {
      return false;
    }
    if (typeof window.beetleConfetti !== "function") {
      return false;
    }
    var cfg = normalizeOptions(opts, sizeArg, colourArg);
    if (!cfg) {
      return false;
    }
    var canvas = resolveCanvas(cfg.canvas);
    if (!canvas) {
      return false;
    }
    window.beetleConfetti(canvas, cfg.kind, cfg.size, cfg.accent, cfg.colour);
    scheduleCleanup(canvas, cfg.kind === "level" ? LEVEL_CLEANUP_MS : REGULAR_CLEANUP_MS);
    return true;
  }

  function celebrateForPoints(opts) {
    if (typeof opts === "number") {
      return burst({ points: opts });
    }
    if (!opts || typeof opts !== "object") {
      return false;
    }
    if (!(Number(opts.points) > 0)) {
      return false;
    }
    return burst(opts);
  }

  function forEvent(ev, canvas) {
    if (!ev || !ev.kind) {
      return false;
    }
    if (ev.kind === "level" || ev.kind === "badge") {
      return burst({ kind: "level", size: 1, accent: ev.colour || null, canvas: canvas || null });
    }
    if (ev.kind === "goal" || ev.kind === "milestone") {
      return burst({ kind: "validated", size: 1, colour: "green", canvas: canvas || null });
    }
    return false;
  }

  function forEvents(events, canvas) {
    if (!Array.isArray(events) || !events.length) {
      return false;
    }
    var fired = false;
    events.forEach(function (ev) {
      if (forEvent(ev, canvas)) {
        fired = true;
      }
    });
    return fired;
  }

  window.addEventListener("pagehide", cleanup);

  var api = {
    Z_INDEX: Z_INDEX,
    CANVAS_ID: CANVAS_ID,
    prefersReducedMotion: prefersReducedMotion,
    sizeForPoints: sizeForPoints,
    prepareCanvas: prepareCanvas,
    scheduleCleanup: scheduleCleanup,
    burst: burst,
    celebrateForPoints: celebrateForPoints,
    forEvent: forEvent,
    forEvents: forEvents,
    cleanup: cleanup,
  };

  window.GameConfetti = api;
  window.gameConfetti = api;
})();
