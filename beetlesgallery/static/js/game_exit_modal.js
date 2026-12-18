/* Unified cross-game Session summary exit modal and sessionStorage sitting tracker.
   Shared by game_play.html, orient_game.html, morph_game.html, and fact_game.html. */
(function () {
  "use strict";

  var SESSION_KEY = "bag:game-session-since";
  var MAX_SESSION_AGE_MS = 12 * 60 * 60 * 1000;
  var switchingMode = false;

  function readSessionSince() {
    var now = Date.now();
    try {
      var raw = window.sessionStorage.getItem(SESSION_KEY);
      var parsed = raw ? parseInt(raw, 10) : NaN;
      if (isFinite(parsed) && parsed > 0 && parsed <= now + 60000 && now - parsed < MAX_SESSION_AGE_MS) {
        return parsed;
      }
      window.sessionStorage.setItem(SESSION_KEY, String(now));
    } catch (_err) {
      /* sessionStorage unavailable */
    }
    return now;
  }

  var currentSince = readSessionSince();

  function restartSession() {
    currentSince = Date.now();
    try {
      window.sessionStorage.setItem(SESSION_KEY, String(currentSince));
    } catch (_err) {
      /* ignore */
    }
    return currentSince;
  }

  function resetSession() {
    currentSince = Date.now();
    try {
      window.sessionStorage.removeItem(SESSION_KEY);
    } catch (_err) {
      /* ignore */
    }
  }

  window.GameSession = {
    since: function () { return currentSince; },
    restart: restartSession,
    reset: resetSession,
    markModeSwitch: function () { switchingMode = true; },
    isSwitchingMode: function () { return switchingMode; },
  };

  function csrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (meta && meta.content) return meta.content;
    var inp = document.querySelector('input[name="csrfmiddlewaretoken"]');
    if (inp && inp.value) return inp.value;
    var staging = document.cookie.match(/(?:^|;\s*)staging_csrftoken=([^;]+)/);
    if (staging) return decodeURIComponent(staging[1]);
    var match = document.cookie.match(/(?:^|;\s*)(?:staging_)?csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  function formatNum(value) {
    if (typeof window.digitGroupsText === "function") {
      return window.digitGroupsText(value);
    }
    return String(value);
  }

  function formatPts(value) {
    var n = Number(value) || 0;
    var decimals = Math.abs(n - Math.round(n)) > 1e-6 ? 1 : 0;
    if (typeof window.digitGroupsText === "function") {
      return window.digitGroupsText(n, decimals);
    }
    return decimals ? n.toFixed(1) : String(Math.round(n));
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function postExit(exitUrl, payload) {
    return fetch(exitUrl, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": csrfToken(),
      },
      body: JSON.stringify(payload),
    }).then(function (res) {
      return res.json().catch(function () { return null; }).then(function (data) {
        if (!res.ok) throw new Error("exit_failed");
        return data;
      });
    });
  }

  function renderLossesTable(headers, rows) {
    var table = el("table", "gem-loss-table");
    var thead = document.createElement("thead");
    var hrow = document.createElement("tr");
    headers.forEach(function (h) {
      var th = el("th", "", h.text);
      if (h.title) th.title = h.title;
      hrow.appendChild(th);
    });
    thead.appendChild(hrow);
    table.appendChild(thead);
    var tbody = document.createElement("tbody");
    rows.forEach(function (cells) {
      var tr = document.createElement("tr");
      cells.forEach(function (c) {
        if (c.icon) {
          var td = el("td", c.cls || "");
          var wrap = el("span", "gem-loss-mode-cell");
          var ic = el("i", "fi " + c.icon);
          ic.setAttribute("aria-hidden", "true");
          wrap.append(ic, el("span", "", c.text));
          td.appendChild(wrap);
          tr.appendChild(td);
        } else {
          tr.appendChild(el("td", c.cls || "", c.text));
        }
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    return table;
  }

  function renderLossesModal(bodyEl, losses) {
    if (!bodyEl) return;
    bodyEl.replaceChildren();
    var answersCount = losses ? (Number(losses.answers) || 0) : 0;
    var lostTotal = losses ? (Number(losses.lost) || 0) : 0;
    var modeRows = losses && Array.isArray(losses.by_mode) ? losses.by_mode
      : (losses && Array.isArray(losses.modes) ? losses.modes : []);
    var wrongTotal = losses ? (Number(losses.wrong) || 0) : 0;
    if (!wrongTotal && modeRows.length) {
      modeRows.forEach(function (m) { wrongTotal += Number(m.wrong) || 0; });
    }
    if (!losses || (!answersCount && lostTotal <= 0 && wrongTotal <= 0)) {
      var noneLost = el("p", "gem-loss-ok");
      var icNone = el("i", "fi fi-rr-check");
      icNone.setAttribute("aria-hidden", "true");
      noneLost.append(icNone, document.createTextNode("No points were lost, well done!"));
      bodyEl.appendChild(noneLost);
      return;
    }

    var nonBeetle = Boolean(losses.has_non_beetle);
    var nounSingle = nonBeetle ? "item" : "beetle";
    var nounPlural = nonBeetle ? "items" : "beetles";

    if (answersCount > 0) {
      bodyEl.appendChild(el(
        "p",
        "gem-sub",
        formatNum(answersCount) + " checked " + (answersCount === 1 ? nounSingle : nounPlural) + " \u00b7 this session"
      ));
    }

    if (lostTotal <= 0 && wrongTotal <= 0) {
      var ok = el("p", "gem-loss-ok");
      var ic = el("i", "fi fi-rr-check");
      ic.setAttribute("aria-hidden", "true");
      ok.append(ic, document.createTextNode("Nothing lost: every checked " + nounSingle + " was fully correct."));
      bodyEl.appendChild(ok);
      return;
    }

    if (lostTotal <= 0 && wrongTotal > 0) {
      bodyEl.appendChild(el(
        "p",
        "gem-sub",
        "No points were deducted, though " + formatNum(wrongTotal) + " checked " +
        (wrongTotal === 1 ? nounSingle + " was" : nounPlural + " were") + " missed."
      ));
    }

    var worst = losses.worst_mode || null;
    if (!worst && losses.top_loss_mode && modeRows.length) {
      worst = modeRows.find(function (m) { return m.name === losses.top_loss_mode; }) || null;
    }
    if (worst && Number(worst.lost) > 0) {
      var banner = el("div", "gem-loss-worst");
      banner.setAttribute("data-testid", "losses-worst-mode");
      var left = el("span", "gem-loss-worst-label");
      if (worst.icon) {
        var wIcon = el("i", "fi " + worst.icon);
        wIcon.setAttribute("aria-hidden", "true");
        left.appendChild(wIcon);
      }
      var labelSpan = document.createElement("span");
      labelSpan.append(document.createTextNode("Most points lost in: "), el("strong", "", worst.name));
      left.appendChild(labelSpan);
      var wLost = Number(worst.lost) || 0;
      var ptsSpan = el(
        "span",
        "gem-loss-bad gem-loss-worst-pts",
        "\u2212" + formatPts(wLost) + (Math.abs(wLost) === 1 ? " pt" : " pts")
      );
      banner.append(left, ptsSpan);
      bodyEl.appendChild(banner);
    }

    if (modeRows.length) {
      var modeTable = renderLossesTable([
        { text: "Game mode" },
        { text: "Checked" },
        { text: "Wrong" },
        { text: "Lost (pts)" },
      ], modeRows.map(function (m) {
        var mLost = Number(m.lost) || 0;
        var mWrong = Number(m.wrong) || 0;
        return [
          { text: m.name, icon: m.icon || "" },
          { text: formatNum(m.checked || 0) },
          { text: formatNum(mWrong), cls: mWrong ? "gem-loss-bad" : "gem-loss-muted" },
          { text: mLost ? "\u2212" + formatPts(mLost) : "0", cls: mLost ? "gem-loss-bad" : "gem-loss-muted" },
        ];
      }));
      modeTable.setAttribute("data-testid", "losses-by-mode");
      bodyEl.appendChild(modeTable);
    }

    if (Array.isArray(losses.items) && losses.items.length) {
      var itemList = el("ul", "gem-loss-list gem-loss-items");
      itemList.setAttribute("data-testid", "losses-items");
      losses.items.forEach(function (item) {
        var li = document.createElement("li");
        var text = (item.mode_name ? item.mode_name + ": " : "") + (item.detail || "");
        li.appendChild(el("span", "gem-loss-item-text", text));
        var iLost = Number(item.lost) || 0;
        li.appendChild(el(
          "span",
          iLost ? "gem-loss-bad gem-loss-item-pts" : "gem-loss-muted gem-loss-item-pts",
          iLost ? "\u2212" + formatPts(iLost) + (Math.abs(iLost) === 1 ? " pt" : " pts") : "0 pts"
        ));
        itemList.appendChild(li);
      });
      bodyEl.appendChild(itemList);
    }

    var hasRankLoss = Array.isArray(losses.ranks) && losses.ranks.some(function (r) {
      return (Number(r.lost) || 0) > 0 || (Number(r.wrong) || 0) > 0 || (Number(r.stopped) || 0) > 0;
    });
    if (Array.isArray(losses.ranks) && losses.ranks.length && (hasRankLoss || !modeRows.length)) {
      bodyEl.appendChild(renderLossesTable([
        { text: "Naming" },
        { text: "Correct" },
        { text: "Wrong" },
        { text: "Stopped", title: "Left blank though the beetle has one" },
        { text: "Lost (pts)" },
      ], losses.ranks.map(function (r) {
        var rLost = Number(r.lost) || 0;
        return [
          { text: r.label },
          { text: formatNum(r.right) },
          { text: formatNum(r.wrong), cls: r.wrong ? "gem-loss-bad" : "gem-loss-muted" },
          { text: formatNum(r.stopped), cls: r.stopped ? "gem-loss-warn" : "gem-loss-muted" },
          { text: rLost ? "\u2212" + formatPts(rLost) : "0", cls: rLost ? "gem-loss-bad" : "gem-loss-muted" },
        ];
      })));
    }
    var hasOddLoss = Array.isArray(losses.odd) && losses.odd.some(function (r) {
      return (Number(r.lost) || 0) > 0 || (Number(r.wrong) || 0) > 0;
    });
    if (Array.isArray(losses.odd) && losses.odd.length && (hasOddLoss || !modeRows.length)) {
      bodyEl.appendChild(renderLossesTable([
        { text: "Odd One Out" },
        { text: "Correct" },
        { text: "Wrong" },
        { text: "Lost (pts)" },
      ], losses.odd.map(function (r) {
        var rLost = Number(r.lost) || 0;
        return [
          { text: r.label },
          { text: formatNum(r.right) },
          { text: formatNum(r.wrong), cls: r.wrong ? "gem-loss-bad" : "gem-loss-muted" },
          { text: rLost ? "\u2212" + formatPts(rLost) : "0", cls: rLost ? "gem-loss-bad" : "gem-loss-muted" },
        ];
      })));
    }
    var hasSelectLoss = Array.isArray(losses.select) && losses.select.some(function (r) {
      return (Number(r.lost) || 0) > 0 || (Number(r.wrong) || 0) > 0 || (Number(r.missed) || 0) > 0;
    });
    if (Array.isArray(losses.select) && losses.select.length && (hasSelectLoss || !modeRows.length)) {
      bodyEl.appendChild(renderLossesTable([
        { text: "Find Them All" },
        { text: "Correct" },
        { text: "Wrong" },
        { text: "Missed", title: "In the group, but not tapped" },
        { text: "Lost (pts)" },
      ], losses.select.map(function (r) {
        var rLost = Number(r.lost) || 0;
        return [
          { text: r.label },
          { text: formatNum(r.right) },
          { text: formatNum(r.wrong), cls: r.wrong ? "gem-loss-bad" : "gem-loss-muted" },
          { text: formatNum(r.missed), cls: r.missed ? "gem-loss-warn" : "gem-loss-muted" },
          { text: rLost ? "\u2212" + formatPts(rLost) : "0", cls: rLost ? "gem-loss-bad" : "gem-loss-muted" },
        ];
      })));
    }
    if (Array.isArray(losses.pair) && losses.pair.length) {
      var ul = el("ul", "gem-loss-list");
      losses.pair.forEach(function (r) {
        var li = document.createElement("li");
        var desc = r.kind === "too_close" ? "called them closer relatives than they are"
          : r.kind === "cautious" ? "played it safe (true, but not as close as they are)"
          : "related beetles called strangers, or the other way round";
        li.appendChild(el("span", "", "Similarity: " + desc + " \u00d7" + formatNum(r.count)));
        var rLost = Number(r.lost) || 0;
        li.appendChild(el("span", "gem-loss-bad", "\u2212" + formatPts(rLost) + " pts"));
        ul.appendChild(li);
      });
      bodyEl.appendChild(ul);
    }
    if (losses.tip) {
      var tip = el("p", "gem-loss-tip");
      var bulb = el("i", "fi fi-rr-bulb");
      bulb.setAttribute("aria-hidden", "true");
      tip.append(bulb, el("span", "", losses.tip));
      bodyEl.appendChild(tip);
    }
  }

  function init() {
    var dlg = document.getElementById("recap");
    if (!dlg) return;

    var exitUrl = dlg.getAttribute("data-exit-url") || "";
    var homeUrl = dlg.getAttribute("data-home-url") || "/game/";
    var titleEl = document.getElementById("recap-title");
    var savingEl = document.getElementById("recap-saving");
    var lineEl = document.getElementById("recap-line");
    var statsEl = document.getElementById("recap-stats");
    var ptsEl = document.getElementById("recap-points");
    var ptsLabelEl = document.getElementById("recap-points-label");
    var rightEl = document.getElementById("recap-right");
    var challengeEl = document.getElementById("recap-challenge");
    var streakEl = document.getElementById("recap-streak");
    var badgesEl = document.getElementById("recap-badges");
    var learnBtn = document.getElementById("recap-learn");
    var homeLink = document.getElementById("recap-home");
    var lossDlg = document.getElementById("recap-losses-dialog");
    var lossBody = document.getElementById("recap-losses-body");

    var leaving = null;
    var recapLosses = null;
    var lastHadActivity = false;
    var activeOpts = {};
    var recapOpened = false;

    function setSaving(on) {
      if (savingEl) savingEl.classList.toggle("hidden", !on);
    }

    function resetModalView(lineText) {
      if (titleEl) titleEl.textContent = "Session summary";
      if (lineEl) lineEl.textContent = lineText || "";
      if (statsEl) statsEl.classList.add("hidden");
      if (badgesEl) {
        badgesEl.replaceChildren();
        badgesEl.classList.add("hidden");
      }
      recapLosses = null;
      if (learnBtn) {
        learnBtn.classList.add("hidden");
        learnBtn.disabled = true;
      }
    }

    function fillRecap(r) {
      var labelled = Number(r.labelled) || 0;
      var noun = labelled === 1 ? "answer" : "answers";
      if (lineEl) {
        lineEl.textContent =
          formatNum(labelled) + " " + noun + " recorded. Level " + r.level + ", " + r.level_name +
          ". " + formatNum(r.today) + " of " + formatNum(r.goal) + " today.";
      }
      if (statsEl) statsEl.classList.remove("hidden");
      var pts = Number(r.points) || 0;
      if (ptsEl) ptsEl.textContent = (pts > 0 ? "+" : "") + formatPts(pts);
      if (ptsLabelEl) ptsLabelEl.textContent = Math.abs(pts) === 1 ? "pt" : "pts";
      if (rightEl) {
        rightEl.textContent = r.scored ? formatNum(r.right) + "/" + formatNum(r.scored) : "-";
        rightEl.className = r.accuracy_tier ? "scale-" + r.accuracy_tier : "";
      }
      if (challengeEl) {
        challengeEl.textContent = r.challenge != null ? formatNum(r.challenge) + "/100" : "-";
        challengeEl.className = r.challenge_tier ? "scale-" + r.challenge_tier : "";
      }
      if (streakEl) streakEl.textContent = String(r.streak || 0);

      recapLosses = r.losses || { answers: 0 };
      if (learnBtn && labelled > 0) {
        learnBtn.classList.remove("hidden");
        learnBtn.disabled = false;
      }

      if (badgesEl) {
        badgesEl.replaceChildren();
        var list = Array.isArray(r.badges) ? r.badges : [];
        badgesEl.classList.toggle("hidden", !list.length);
        list.forEach(function (b) {
          var row = el("div", "gem-badge");
          var ic = el("i", "fi " + b.icon + " scale-" + (b.tier || "none"));
          ic.setAttribute("aria-hidden", "true");
          var txt = document.createElement("div");
          txt.append(el("strong", "", "New badge: " + b.name), el("small", "", b.how || ""));
          row.append(ic, txt);
          badgesEl.appendChild(row);
        });
        if (list.length) {
          if (typeof activeOpts.onConfetti === "function") {
            activeOpts.onConfetti();
          } else if (window.GameConfetti && typeof window.GameConfetti.burst === "function") {
            window.GameConfetti.burst();
          }
        }
      }
    }

    function openDialog(d) {
      if (!d) return;
      if (typeof d.showModal === "function") {
        if (!d.open) d.showModal();
      } else {
        d.setAttribute("open", "");
      }
    }

    function closeDialog(d) {
      if (!d) return;
      if (typeof d.close === "function") {
        if (d.open) d.close();
      } else {
        d.removeAttribute("open");
      }
    }

    function isOpen() {
      return Boolean(dlg.open);
    }

    function lossesOpen() {
      return Boolean(lossDlg && lossDlg.open);
    }

    function closeLosses() {
      closeDialog(lossDlg);
    }

    function stay() {
      closeLosses();
      closeDialog(dlg);
      var hadActivity = lastHadActivity;
      var pending = leaving;
      var onStay = activeOpts.onStay;
      Promise.resolve(pending).then(function () {
        recapOpened = false;
        if (hadActivity) {
          restartSession();
        }
        if (typeof onStay === "function") {
          onStay({ hadActivity: hadActivity });
        }
      });
    }

    function open(opts) {
      if (leaving || isOpen()) return;
      activeOpts = opts || {};
      recapOpened = true;
      lastHadActivity = false;
      resetModalView("Adding up your session\u2026");
      setSaving(true);
      openDialog(dlg);

      var payload = { since: window.GameSession.since() };
      if (activeOpts.round) payload.round = activeOpts.round;
      leaving = postExit(exitUrl, payload)
        .catch(function () { return postExit(exitUrl, payload); })
        .catch(function () { return null; });

      leaving.then(function (data) {
        leaving = null;
        setSaving(false);
        if (!isOpen()) return;
        if (data && data.recap && data.recap.labelled > 0) {
          lastHadActivity = true;
          fillRecap(data.recap);
        } else if (data) {
          resetModalView("No answers recorded in this session yet.");
        } else {
          resetModalView("Your answers are saved. Your score is on Play home.");
        }
      });
    }

    dlg.addEventListener("click", function (event) {
      if (event.target === dlg || event.target.closest("[data-gem-stay]")) {
        event.preventDefault();
        stay();
      }
    });

    if (learnBtn && lossDlg) {
      learnBtn.addEventListener("click", function () {
        renderLossesModal(lossBody, recapLosses);
        openDialog(lossDlg);
      });
      lossDlg.addEventListener("click", function (event) {
        if (event.target === lossDlg || event.target.closest("[data-recap-losses-close]")) {
          event.preventDefault();
          closeLosses();
        }
      });
    }

    if (homeLink) {
      homeLink.addEventListener("click", function () {
        resetSession();
        window.GameSession.markModeSwitch();
        if (typeof activeOpts.onExit === "function") {
          activeOpts.onExit();
        }
        if (typeof window.showPageLoading === "function") {
          window.showPageLoading(true);
        }
      });
    }

    // Capture-phase Escape: close Losses dialog first, then Session summary modal before underlying page handlers
    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape") return;
      if (lossesOpen()) {
        event.preventDefault();
        event.stopImmediatePropagation();
        closeLosses();
        return;
      }
      if (isOpen()) {
        event.preventDefault();
        event.stopImmediatePropagation();
        stay();
      }
    }, true);

    // Auto-wire standard Exit links on pages that don't register custom options (Morphology, Fact Check, Orientation)
    ["mg-exit", "fg-exit", "og-exit"].forEach(function (id) {
      var trigger = document.getElementById(id);
      if (!trigger) return;
      trigger.addEventListener("click", function (event) {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        open({
          onConfetti: function () {
            if (window.GameConfetti && typeof window.GameConfetti.burst === "function") {
              window.GameConfetti.burst();
            }
          },
        });
      });
    });

    // Unified goodbye beacon on unexpected page leave for Morphology and Fact Check (game_play manages its own round beacon)
    if (!document.getElementById("game")) {
      window.addEventListener("pagehide", function () {
        if (recapOpened || window.GameSession.isSwitchingMode() || !exitUrl || !navigator.sendBeacon) return;
        var fd = new FormData();
        fd.append("csrfmiddlewaretoken", csrfToken());
        fd.append("since", String(window.GameSession.since()));
        fd.append("beacon", "1");
        navigator.sendBeacon(exitUrl, fd);
      });
    }

    window.GameExitModal = {
      open: open,
      stay: stay,
      isOpen: isOpen,
      lossesOpen: lossesOpen,
      closeLosses: closeLosses,
      renderLossesModal: renderLossesModal,
      homeUrl: homeUrl,
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
