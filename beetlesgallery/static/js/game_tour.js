// Help for new players across all game shells (templates/beetles/includes/game_tour.html):
//  * a walkthrough covering all 8 game modes and every visible control, the first time they play (or with ?tour=1);
//  * for their first few days, when a session starts, how to report a photo that looks wrong.
// Both wait for the first round ("game:item-shown"), and pause keyboard shortcuts while open
// (data-overlay-open). Esc and back buttons close them ("game:close-overlays").
(function () {
  const tour = document.getElementById("tour");
  const tip = document.getElementById("report-tip");
  if (!tour) return;
  const $ = (id) => document.getElementById(id);
  const HAS_KEYBOARD = typeof window.matchMedia === "function"
    ? Boolean(window.matchMedia("(hover: hover) and (pointer: fine)").matches)
    : true;

  // All 8 game modes in progression order (shown in the walkthrough overview card)
  const ALL_MODES = [
    { name: "Aspect", desc: "Pick 1 to 3 camera angles of a beetle photo, or Unclear. Use Flag if it is not a beetle." },
    { name: "Morphology Map", desc: "Tap/click the requested body part on the photo, or pick the closest numbered location." },
    { name: "Odd One Out", desc: "Pick the beetle or beetles that do not belong to the group." },
    { name: "Similarity", desc: "Judge how closely related two beetles (A and B) are." },
    { name: "Find Them All", desc: "Select every beetle in the grid that matches the prompted group." },
    { name: "Morphology Picker", desc: "Select every beetle in the grid showing the described body part trait." },
    { name: "Fact Check", desc: "Open the cited paper and pick the statement the source supports." },
    { name: "Naming", desc: "Name the beetle rank by rank from subfamily to species, stopping where you are sure." },
  ];

  const STEPS = [
    {
      center: true,
      wide: true,
      modes: ALL_MODES,
      text: "Welcome to the game! Eight modes build your skills step by step, from camera angles to naming species:",
    },
    {
      el: "photos",
      selectors: [".og-photo-area", "[data-mg='photo-wrap']", ".mg-match-grid", ".fg-source-stage"],
      text: (target) => (
        target && target.classList && target.classList.contains("fg-source-stage")
          ? "This is the cited publication for the round. Open the source to check which statement it supports."
          : "This is the beetle. Tap it to inspect the full photo."
      ),
    },
    {
      el: "light-btn",
      selectors: ["[data-og-light-toggle]", "[data-mg='light-toggle']"],
      text: "Photo too dark? Lighting makes it brighter or sharper.",
    },
    {
      el: "orient-panel",
      selectors: [".og-orient-menu", ".og-choices"],
      text: "Aspect: pick 1 to 3 camera angles shown in the photo, or choose Unclear. Use Flag if it is not a beetle.",
    },
    {
      el: "ranks",
      text: "Name it as far as you're sure: subfamily, tribe, genus, species. Stop where you're unsure.",
    },
    {
      el: "ladder",
      text: "Are A and B related? Pick the lowest line you're sure of.",
    },
    {
      el: "rank-lock",
      text: "Start with the big groups. Tribe, genus and species open one by one after a few beetles.",
    },
    {
      el: "find-btn-genus",
      text: () => (HAS_KEYBOARD
        ? "Long list? Tap the magnifier, or just start typing, to search it."
        : "Long list? Tap the magnifier to search it."),
    },
    {
      el: "skip",
      selectors: ['[data-testid="og-skip-btn"]', '[data-testid="mg-skip"]', '[data-testid="fg-skip"]'],
      text: () => (HAS_KEYBOARD
        ? "Not sure? Skip (X) moves on. It costs very little or nothing."
        : "Not sure? Skip moves on. It costs very little or nothing."),
    },
    {
      el: "back",
      selectors: ['[data-testid="og-back-btn"]', '[data-testid="mg-back"]', '[data-testid="fg-back"]'],
      text: () => (HAS_KEYBOARD
        ? "Previous (Backspace) shows your previous round and what you answered."
        : "Previous shows your previous round and what you answered."),
    },
    {
      el: "submit",
      selectors: ['[data-testid="og-submit"]', '[data-testid="mg-answer"]', '[data-testid="fg-answer"]'],
      text: "Submit locks in your answer and shows what it earned; Next brings the next beetle. Naming a beetle earns the most points, but a sure tribe beats a wrong genus.",
    },
    {
      el: "chip",
      selectors: ["#og-chip", "#mg-goal-chip", "#fg-goal-chip"],
      text: "Beetles today against your daily goal. The flame is your streak: days in a row you reached the goal.",
    },
    {
      el: "progress-btn",
      selectors: ["#og-progress-btn", "#mg-history-btn", "#fg-history-btn"],
      text: "Your level, points, streak, and any unlocks or badges earned in this session. Tap here any time.",
    },
    {
      el: "open-help",
      selectors: ["#og-info-btn", "#mg-info-btn", "#fg-info-btn"],
      text: () => (HAS_KEYBOARD
        ? "How to play and keyboard shortcuts: the rules in short, any time."
        : "How to play: the rules in short, any time."),
    },
    {
      el: "toolbar",
      selectors: [".og-toolbar", ".mg-toolbar", ".fg-toolbar", "#game-mode-btn"],
      text: "Pick the game and a focus here once you've unlocked them.",
    },
    { el: "report-chip-0", selectors: ["[data-og-flag-open]", "[data-mg-report-open]"], text: "Bad photo (blurry, not a beetle, a box that misses it)? Tap Flag here, at the bottom left of the photo. You lose no points. A photo must show a good part of the beetle." },
    {
      el: "exit",
      selectors: ["#og-exit", "#mg-exit", "#fg-exit"],
      text: "No timer: take your time, use keys or references, and leave any time. You'll see how the session went.",
    },
  ];

  function visible(el) {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const style = getComputedStyle(el);   // a grid tile's Flag waits, see-through, for the pointer (r7): not a step
    return r.width > 0 && r.height > 0 && style.visibility !== "hidden" && style.opacity !== "0";
  }

  function resolveTarget(step) {
    if (!step || step.center) return null;
    if (step.el) {
      const primary = $(step.el);
      if (visible(primary)) return primary;
    }
    if (Array.isArray(step.selectors)) {
      for (let i = 0; i < step.selectors.length; i += 1) {
        const matches = document.querySelectorAll(step.selectors[i]);
        for (let j = 0; j < matches.length; j += 1) {
          if (visible(matches[j])) return matches[j];
        }
      }
    }
    return null;
  }

  function renderExtra(step) {
    const extra = $("tour-extra");
    if (!extra) return;
    extra.replaceChildren();
    if (!step || !Array.isArray(step.modes) || !step.modes.length) {
      extra.classList.add("hidden");
      return;
    }
    const list = document.createElement("ol");
    list.className = "tour-modes-list";
    list.setAttribute("data-testid", "tour-modes-list");
    step.modes.forEach((item, idx) => {
      const li = document.createElement("li");
      const num = document.createElement("span");
      num.className = "tour-mode-num";
      num.textContent = String(idx + 1);
      const body = document.createElement("span");
      const name = document.createElement("span");
      name.className = "tour-mode-name";
      name.textContent = item.name + ": ";
      body.append(name, document.createTextNode(item.desc));
      li.append(num, body);
      list.appendChild(li);
    });
    extra.appendChild(list);
    extra.classList.remove("hidden");
  }

  let steps = [];
  let at = 0;
  function place() {
    const step = steps[at];
    if (!step) return;
    const el = resolveTarget(step);
    const spot = $("tour-spot");
    const bubble = $("tour-bubble");
    $("tour-text").textContent = typeof step.text === "function" ? step.text(el) : step.text;
    renderExtra(step);
    $("tour-count").textContent = "Step " + (at + 1) + " of " + steps.length;
    $("tour-back").disabled = at === 0;
    $("tour-next").textContent = at === steps.length - 1 ? "Let's play" : "Next";
    bubble.classList.toggle("tour-wide", Boolean(step.wide));
    if (!el) {
      spot.classList.add("none");
      Object.assign(spot.style, { left: "", top: "", width: "", height: "" });
      bubble.classList.add("tour-center");
      bubble.style.top = "";
      $("tour-next").focus({ preventScroll: true });
      return;
    }
    spot.classList.remove("none");
    bubble.classList.remove("tour-center");
    if (typeof el.scrollIntoView === "function") {
      try { el.scrollIntoView({ block: "nearest", inline: "nearest" }); } catch (e) { el.scrollIntoView(); }
    }
    const r = el.getBoundingClientRect();
    const pad = 6;
    Object.assign(spot.style, {
      left: r.left - pad + "px",
      top: r.top - pad + "px",
      width: r.width + 2 * pad + "px",
      height: r.height + 2 * pad + "px",
    });
    // Place the bubble where there is more room: below the element or above it, clamped inside the viewport
    const h = bubble.offsetHeight || 120;
    const below = r.bottom + pad + 12;
    const top = innerHeight - below >= h + 12 ? below : Math.max(12, r.top - pad - 12 - h);
    bubble.style.top = Math.max(12, Math.min(top, innerHeight - h - 12)) + "px";
    $("tour-next").focus({ preventScroll: true });
  }
  function openTour(custom) {
    steps = (custom || STEPS).filter((s) => s.center || Boolean(resolveTarget(s)));
    if (!steps.length) return;
    at = 0;
    tour.classList.remove("hidden");
    tour.setAttribute("data-overlay-open", "");
    place();
  }
  function closeTour() {
    tour.classList.add("hidden");
    tour.removeAttribute("data-overlay-open");
  }
  $("tour-next").addEventListener("click", () => { if (at < steps.length - 1) { at += 1; place(); } else closeTour(); });
  $("tour-back").addEventListener("click", () => { if (at > 0) { at -= 1; place(); } });
  $("tour-skip").addEventListener("click", closeTour);
  addEventListener("resize", () => { if (!tour.classList.contains("hidden")) place(); });

  // ---- the report tip: first few days, at most a few times on this device ----
  const TIP_KEY = "game-report-tip-shown";
  function tipCount() { try { return Number(localStorage.getItem(TIP_KEY)) || 0; } catch (e) { return 0; } }
  function recapOpen() {
    const recap = $("recap");
    if (!recap) return false;
    const tag = recap.tagName ? String(recap.tagName).toUpperCase() : "";
    if (tag === "DIALOG") return Boolean(recap.open);
    return Boolean(recap.open || !recap.classList.contains("hidden"));
  }
  function openTip() {
    if (!tip) return;
    if (recapOpen()) return;
    tip.classList.remove("hidden");
    tip.setAttribute("data-overlay-open", "");
    try { localStorage.setItem(TIP_KEY, String(tipCount() + 1)); } catch (e) { /* private mode */ }
    if ($("report-tip-ok")) $("report-tip-ok").focus({ preventScroll: true });
  }
  function closeTip() {
    if (!tip) return;
    tip.classList.add("hidden");
    tip.removeAttribute("data-overlay-open");
  }
  if ($("report-tip-ok")) $("report-tip-ok").addEventListener("click", closeTip);
  if ($("report-tip-show")) {
    $("report-tip-show").addEventListener("click", () => {
      closeTip();
      // point at the Flag on the photo itself
      const chip = $("report-chip-0") || document.querySelector("[data-og-flag-open], [data-mg-report-open]");
      if (!chip) return;
      chip.classList.add("tour-pulse");
      setTimeout(() => chip.classList.remove("tour-pulse"), 5000);
    });
  }

  // Both close with Esc and back button; their own keys don't reach the game
  document.addEventListener("game:close-overlays", () => { closeTour(); closeTip(); });
  addEventListener("keydown", (e) => {
    const open = !tour.classList.contains("hidden") ? "tour" : (tip && !tip.classList.contains("hidden")) ? "tip" : "";
    if (!open) return;
    if (e.key === "Escape") { open === "tour" ? closeTour() : closeTip(); }
    else if (open === "tour" && (e.key === "Enter" || e.key === "ArrowRight")) $("tour-next").click();
    else if (open === "tour" && e.key === "ArrowLeft") $("tour-back").click();
    else if (open === "tip" && e.key === "Enter") closeTip();
    else return;
    e.preventDefault();
    e.stopImmediatePropagation();
  }, true);

  let started = false;
  function launchIfNeeded() {
    if (started) return;
    started = true;
    // give the photos a moment to lay out
    setTimeout(() => {
      if (recapOpen()) return;
      if (tour.dataset.first === "1") openTour();
      else if (tour.dataset.reportTip === "1" && tipCount() < 3) openTip();
    }, 350);
  }
  document.addEventListener("game:item-shown", launchIfNeeded);

  // Fallback for standalone pages with server-rendered initial cards when ?tour=1 is requested
  function checkPreloaded() {
    if (started || tour.dataset.first !== "1") return;
    const preloaded = document.querySelector("#og-card .og-stage, #mg-card .mg-card, #fg-card .fg-card");
    if (preloaded) launchIfNeeded();
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => setTimeout(checkPreloaded, 250));
  } else {
    setTimeout(checkPreloaded, 250);
  }

  // A feature that just unlocked (a new level): point it out once, on this device. [{key, el, text}]
  function unlocked(list) {
    const fresh = list.filter((s) => {
      try {
        if (localStorage.getItem("game-unlock-tip-" + s.key)) return false;
        localStorage.setItem("game-unlock-tip-" + s.key, "1");
      } catch (e) { /* private window: show it anyway */ }
      return true;
    });
    if (fresh.length) setTimeout(() => openTour(fresh), 600);   // after the level-up toast and confetti
  }
  window.gameTour = { open: () => openTour(), unlocked, modes: ALL_MODES.slice() };
})();
