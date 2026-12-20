/* Shared non-blocking session stats, unlocks, and mode history popover controller
   for orient_game.html, morph_game.html, and fact_game.html.
   Shares sessionStorage key "bag:game-session-achievements" with game_play.html so
   session counts and earned unlocks carry seamlessly across mode switches. */
(function () {
  "use strict";

  var SESSION_ACH_KEY = "bag:game-session-achievements";
  var SESSION_ACH_TTL_MS = 60 * 60000;
  var COMBO_PERFECT = 20;

  function formatNum(value) {
    if (typeof window.digitGroupsText === "function") {
      return window.digitGroupsText(value);
    }
    return String(value);
  }

  function safeIconClass(name, fallback) {
    return /^fi-rr-[a-z0-9-]+$/.test(name || "") ? name : fallback;
  }

  function safeHexColour(value) {
    return /^#[0-9a-fA-F]{3,8}$/.test(value || "") ? value : "";
  }

  function comboStep(n) {
    if (n >= COMBO_PERFECT) return "excellent";
    if (n >= 17) return "great";
    if (n >= 14) return "good";
    if (n >= 10) return "decent";
    if (n >= 5) return "fair";
    return "none";
  }

  function sessionSince() {
    if (window.GameSession && typeof window.GameSession.since === "function") {
      return window.GameSession.since();
    }
    return Date.now();
  }

  function init() {
    var pop = document.getElementById("progress-pop");
    if (!pop || pop._ppBound) return;
    var btn = document.querySelector("[data-pp-trigger]")
      || document.getElementById("og-progress-btn")
      || document.getElementById("mg-history-btn")
      || document.getElementById("fg-history-btn")
      || document.getElementById("progress-btn");
    if (!btn) return;
    pop._ppBound = true;

    var dot = document.getElementById("progress-dot");
    var levelChip = document.getElementById("level-chip");
    var barRow = document.getElementById("pp-bar-row");
    var lvFrom = document.getElementById("pp-lv-from");
    var lvFill = document.getElementById("pp-lv-fill");
    var lvTo = document.getElementById("pp-lv-to");
    var sessionVal = document.getElementById("pp-session-val");
    var sessionUnit = document.getElementById("pp-session-unit");
    var todayVal = document.getElementById("pp-today-val");
    var streakVal = document.getElementById("pp-streak-val");
    var streakUnit = document.getElementById("pp-streak-unit");
    var comboEl = document.getElementById("combo");
    var comboText = document.getElementById("combo-text");
    var achList = document.getElementById("session-achievements-list");
    var achEmpty = document.getElementById("session-achievements-empty");
    var achCount = document.getElementById("pp-ach-count");

    var singularUnit = pop.getAttribute("data-session-singular") || "beetle";
    var pluralUnit = pop.getAttribute("data-session-plural") || "beetles";

    var sessionLabelled = 0;
    var sessionAchievements = [];
    var unreadAchievements = 0;
    var combo = 0;
    var pointerInside = false;

    function isOpen() {
      return !pop.classList.contains("hidden");
    }

    function updateSessionCountMetric() {
      if (sessionVal) {
        sessionVal.textContent = formatNum(sessionLabelled);
      }
      if (sessionUnit) {
        sessionUnit.textContent = sessionLabelled === 1 ? singularUnit : pluralUnit;
      }
    }

    function saveSessionStats() {
      try {
        window.sessionStorage.setItem(SESSION_ACH_KEY, JSON.stringify({
          since: sessionSince(),
          labelled: sessionLabelled,
          items: sessionAchievements,
        }));
      } catch (_err) {
        /* sessionStorage unavailable */
      }
    }

    function loadSessionStats() {
      try {
        var raw = window.sessionStorage.getItem(SESSION_ACH_KEY);
        if (!raw) return;
        var saved = JSON.parse(raw);
        if (!saved || !Array.isArray(saved.items)) return;
        if (Date.now() - (saved.since || 0) > SESSION_ACH_TTL_MS) {
          window.sessionStorage.removeItem(SESSION_ACH_KEY);
          return;
        }
        sessionLabelled = Number(saved.labelled) || 0;
        sessionAchievements = saved.items.slice(0, 40);
      } catch (_err) {
        /* ignore malformed storage */
      }
    }

    function renderSessionAchievements() {
      if (dot) {
        dot.classList.toggle("hidden", unreadAchievements <= 0);
      }
      if (!achList || !achEmpty) return;
      if (!sessionAchievements.length) {
        achList.textContent = "";
        achList.classList.add("hidden");
        achEmpty.classList.remove("hidden");
        if (achCount) achCount.classList.add("hidden");
        return;
      }
      achEmpty.classList.add("hidden");
      achList.classList.remove("hidden");
      if (achCount) {
        achCount.textContent = formatNum(sessionAchievements.length);
        achCount.classList.remove("hidden");
      }
      var frag = document.createDocumentFragment();
      sessionAchievements.forEach(function (entry) {
        var li = document.createElement("li");
        li.className = "pp-ach-item";

        var iconWrap = document.createElement("span");
        iconWrap.className = "pp-ach-icon";
        var hex = safeHexColour(entry.colour);
        if (hex) {
          iconWrap.style.background = hex;
          iconWrap.style.color = "#ffffff";
        }
        var ic = document.createElement("i");
        ic.className = "fi " + safeIconClass(entry.icon, "fi-rr-star");
        ic.setAttribute("aria-hidden", "true");
        iconWrap.appendChild(ic);

        var body = document.createElement("div");
        body.className = "pp-ach-body";
        var top = document.createElement("div");
        top.className = "pp-ach-top";
        var title = document.createElement("span");
        title.className = "pp-ach-title";
        title.textContent = entry.title;
        var kind = document.createElement("span");
        kind.className = "pp-ach-kind";
        kind.textContent = entry.kindLabel || "Unlock";
        top.appendChild(title);
        top.appendChild(kind);
        body.appendChild(top);
        if (entry.text) {
          var desc = document.createElement("div");
          desc.className = "pp-ach-desc";
          desc.textContent = entry.text;
          body.appendChild(desc);
        }
        li.appendChild(iconWrap);
        li.appendChild(body);
        frag.appendChild(li);
      });
      if (typeof achList.replaceChildren === "function") {
        achList.replaceChildren(frag);
      } else {
        achList.textContent = "";
        achList.appendChild(frag);
      }
    }

    function addSessionAchievement(entry) {
      if (!entry || !entry.id || !entry.title) return;
      for (var i = 0; i < sessionAchievements.length; i += 1) {
        if (sessionAchievements[i].id === entry.id) return;
      }
      sessionAchievements.unshift(entry);
      if (sessionAchievements.length > 40) {
        sessionAchievements = sessionAchievements.slice(0, 40);
      }
      if (!isOpen()) {
        unreadAchievements += 1;
      }
      saveSessionStats();
      renderSessionAchievements();
    }

    function recordEvent(ev) {
      if (!ev || !ev.kind) return;
      if (ev.kind === "level") {
        addSessionAchievement({
          id: "level:" + ev.level,
          kindLabel: "Level",
          title: ev.title + (ev.level_name ? " \u00b7 " + ev.level_name : ""),
          text: "Reached this session",
          icon: ev.icon || "fi-rr-egg",
          colour: ev.colour || "",
        });
        if (Array.isArray(ev.unlocked)) {
          ev.unlocked.forEach(function (perk) {
            addSessionAchievement({
              id: "unlock:" + perk,
              kindLabel: "Unlock",
              title: perk,
              text: "Unlocked at " + ev.title,
              icon: "fi-rr-unlock",
              colour: "",
            });
          });
        }
      } else if (ev.kind === "rank") {
        addSessionAchievement({
          id: "rank:" + ev.title,
          kindLabel: "Rank",
          title: ev.title,
          text: ev.text || "",
          icon: "fi-rr-unlock",
          colour: "",
        });
      } else if (ev.kind === "proposals") {
        addSessionAchievement({
          id: "unlock:proposals",
          kindLabel: "Unlock",
          title: ev.title || "Your labels now count",
          text: "Sent to curators as suggestions",
          icon: "fi-rr-badge-check",
          colour: "",
        });
      } else if (ev.kind === "badge") {
        addSessionAchievement({
          id: "badge:" + ev.title,
          kindLabel: "Badge",
          title: ev.title,
          text: ev.text || "",
          icon: ev.icon || "fi-rr-medal",
          colour: ev.colour || "",
        });
      } else if (ev.kind === "goal") {
        addSessionAchievement({
          id: "goal:" + (ev.text || "today"),
          kindLabel: "Goal",
          title: ev.title || "Daily goal reached",
          text: ev.text || "",
          icon: "fi-rr-bullseye-arrow",
          colour: "#16a34a",
        });
      } else if (ev.kind === "milestone") {
        addSessionAchievement({
          id: "milestone:" + ev.title,
          kindLabel: "Milestone",
          title: ev.title,
          text: ev.text || "",
          icon: "fi-rr-trophy",
          colour: "",
        });
      } else if (ev.kind === "combo") {
        addSessionAchievement({
          id: "combo:" + ev.title,
          kindLabel: "Combo",
          title: ev.title,
          text: ev.text || "",
          icon: "fi-rr-bolt",
          colour: "",
        });
      }
    }

    function recordEvents(events) {
      if (!Array.isArray(events) || !events.length) return;
      events.forEach(recordEvent);
    }

    function renderCombo() {
      if (!comboEl) return;
      var visible = combo >= 2;
      comboEl.classList.toggle("hidden", !visible);
      if (!visible) return;
      var step = comboStep(combo);
      Array.prototype.slice.call(comboEl.classList).forEach(function (cls) {
        if (cls.indexOf("scale-") === 0) {
          comboEl.classList.remove(cls);
        }
      });
      comboEl.classList.add("scale-chip-" + step);
      if (step === "excellent") {
        comboEl.classList.add("scale-glow");
      }
      if (comboText) {
        comboText.textContent = formatNum(combo) + " in a row";
      }
      comboEl.title = combo >= COMBO_PERFECT
        ? combo + " in a row: perfect!"
        : combo + " in a row without skipping. " + COMBO_PERFECT + " is perfect.";
    }

    function recordAnswer(answered) {
      if (answered) {
        sessionLabelled += 1;
        combo += 1;
        updateSessionCountMetric();
        saveSessionStats();
        renderCombo();
        if (combo === COMBO_PERFECT) {
          var perfEv = { kind: "combo", title: "Perfect streak!", text: COMBO_PERFECT + " in a row. Keep it going." };
          recordEvent(perfEv);
          if (window.GamePopups && typeof window.GamePopups.show === "function") {
            window.GamePopups.show(perfEv);
          }
        } else if (combo === 10 || combo === 50 || combo === 100) {
          var milestoneEv = { kind: "combo", title: combo + " in a row!", text: "No skips. Keep it going." };
          recordEvent(milestoneEv);
          if (window.GamePopups && typeof window.GamePopups.show === "function") {
            window.GamePopups.show(milestoneEv);
          }
        }
      } else {
        combo = 0;
        renderCombo();
      }
    }

    function update(chip) {
      if (!chip) return;
      var level = Number(chip.level);
      if (level && levelChip) {
        levelChip.classList.remove("hidden");
        var left = document.createElement("span");
        left.className = "pp-level-left";
        var ic = document.createElement("i");
        ic.className = "fi " + safeIconClass(chip.level_icon, "fi-rr-egg");
        ic.setAttribute("aria-hidden", "true");
        left.appendChild(ic);
        left.appendChild(document.createTextNode("Level " + level + (chip.level_name ? " \u00b7 " + chip.level_name : "")));

        var pts = document.createElement("span");
        pts.className = "pp-level-pts";
        var scoreNum = chip.score !== undefined && chip.score !== null ? Number(chip.score) : 0;
        var hasNext = chip.next_at !== undefined && chip.next_at !== null;
        if (hasNext) {
          pts.textContent = formatNum(scoreNum) + "/" + formatNum(chip.next_at) + " points";
          levelChip.title = formatNum(Math.max(0, Number(chip.next_at) - scoreNum)) + " points to Level " + (level + 1);
        } else {
          pts.textContent = formatNum(scoreNum) + " points \u00b7 Top level";
          levelChip.title = "Top level";
        }
        if (typeof levelChip.replaceChildren === "function") {
          levelChip.replaceChildren(left, pts);
        } else {
          levelChip.textContent = "";
          levelChip.appendChild(left);
          levelChip.appendChild(pts);
        }

        var pctNum;
        if (!hasNext) {
          pctNum = 100;
        } else if (typeof chip.level_progress === "number") {
          pctNum = Math.max(0, Math.min(100, Math.round(chip.level_progress * 100)));
        } else if (typeof chip.level_pct === "number") {
          pctNum = Math.max(0, Math.min(100, Math.round(chip.level_pct)));
        } else {
          pctNum = 0;
        }
        if (barRow) {
          barRow.classList.remove("hidden");
          if (lvFrom) lvFrom.textContent = "Level " + level;
          if (lvTo) lvTo.textContent = hasNext ? "Level " + (level + 1) : "Top";
          if (lvFill) lvFill.style.width = pctNum + "%";
        }
      } else if (typeof chip.level_pct === "number" && lvFill) {
        lvFill.style.width = Math.max(0, Math.min(100, Math.round(chip.level_pct))) + "%";
      }

      if (todayVal && chip.today !== undefined && chip.goal !== undefined) {
        var todayNum = Number(chip.today) || 0;
        var goalNum = Number(chip.goal) || 0;
        var lit = Boolean(chip.goal_met || (goalNum > 0 && todayNum >= goalNum));
        todayVal.textContent = formatNum(todayNum) + "/" + formatNum(goalNum) + (lit ? " \u2713" : "");
      }

      if (streakVal && chip.streak !== undefined) {
        var st = Number(chip.streak) || 0;
        streakVal.textContent = formatNum(st);
        if (streakUnit) {
          streakUnit.textContent = st === 1 ? "day" : "days";
        }
      }
      updateSessionCountMetric();
    }

    function resetSession() {
      sessionLabelled = 0;
      sessionAchievements = [];
      unreadAchievements = 0;
      combo = 0;
      try {
        window.sessionStorage.removeItem(SESSION_ACH_KEY);
      } catch (_err) {
        /* ignore */
      }
      updateSessionCountMetric();
      renderCombo();
      renderSessionAchievements();
    }

    function toggle(forceOpen) {
      var show = typeof forceOpen === "boolean" ? forceOpen : !isOpen();
      pop.classList.toggle("hidden", !show);
      btn.setAttribute("aria-expanded", show ? "true" : "false");
      if (show && unreadAchievements > 0) {
        unreadAchievements = 0;
        if (dot) dot.classList.add("hidden");
      }
    }

    function isInsideOpenDialog(target) {
      if (!target || typeof target.closest !== "function") return false;
      return Boolean(target.closest("dialog[open]"));
    }

    function closeOnOutside(e) {
      if (!isOpen()) {
        pointerInside = false;
        return;
      }
      var target = e.target;
      if (isInsideOpenDialog(target)) {
        if (e.type === "pointerdown") pointerInside = true;
        return;
      }
      var inside = Boolean(target && (pop.contains(target) || btn.contains(target)));
      if (e.type === "pointerdown") {
        pointerInside = inside;
        if (!inside) toggle(false);
        return;
      }
      var wasInside = pointerInside;
      pointerInside = false;
      if (!inside && !wasInside) toggle(false);
    }

    btn.addEventListener("click", function () {
      toggle();
    });
    document.addEventListener("pointerdown", closeOnOutside, true);
    document.addEventListener("click", closeOnOutside, true);
    document.addEventListener("game:close-overlays", function () {
      toggle(false);
    });
    document.addEventListener("keydown", function (e) {
      if (e.key !== "Escape" || !isOpen()) return;
      if (document.querySelector("dialog[open]")) return;
      var modePicker = document.getElementById("game-mode-picker");
      if (modePicker && modePicker.open) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      toggle(false);
      if (typeof btn.focus === "function") btn.focus();
    }, true);

    loadSessionStats();
    updateSessionCountMetric();
    renderSessionAchievements();

    window.GameProgressPopover = {
      open: function () { toggle(true); },
      close: function () { toggle(false); },
      toggle: toggle,
      isOpen: isOpen,
      update: update,
      recordAnswer: recordAnswer,
      recordEvents: recordEvents,
      resetSession: resetSession,
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
