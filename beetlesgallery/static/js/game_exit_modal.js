/* Unified cross-game Session summary exit modal and sessionStorage sitting tracker.
   Shared by game_play.html, orient_game.html, morph_game.html, and fact_game.html. */
(function () {
  "use strict";

  var SESSION_KEY = "bag:game-session-since";
  var SESSION_ACH_KEY = "bag:game-session-achievements";
  var MAX_SESSION_AGE_MS = 12 * 60 * 60 * 1000;
  var switchingMode = false;

  function resetProgressPopover() {
    if (window.GameProgressPopover && typeof window.GameProgressPopover.resetSession === "function") {
      window.GameProgressPopover.resetSession();
      return;
    }
    try {
      window.sessionStorage.removeItem(SESSION_ACH_KEY);
    } catch (_err) {
      /* ignore */
    }
  }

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
    resetProgressPopover();
    return currentSince;
  }

  function resetSession() {
    currentSince = Date.now();
    try {
      window.sessionStorage.removeItem(SESSION_KEY);
    } catch (_err) {
      /* ignore */
    }
    resetProgressPopover();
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

  function openDialogEl(d) {
    if (!d) return;
    if (typeof d.showModal === "function") {
      if (!d.open) d.showModal();
    } else {
      d.setAttribute("open", "");
    }
  }

  function closeDialogEl(d) {
    if (!d) return;
    if (typeof d.close === "function") {
      if (d.open) d.close();
    } else {
      d.removeAttribute("open");
    }
  }

  function makeLossesInfoButton() {
    var btn = el("button", "gem-loss-info-btn hit-area");
    btn.type = "button";
    btn.setAttribute("data-info-dialog-open", "losses-info-dialog");
    btn.setAttribute("aria-haspopup", "dialog");
    btn.setAttribute("aria-controls", "losses-info-dialog");
    btn.setAttribute("title", "How points can be lost");
    btn.setAttribute("aria-label", "How points can be lost");
    btn.setAttribute("data-testid", "losses-info-btn");
    var icon = el("i", "fi fi-rr-info");
    icon.setAttribute("aria-hidden", "true");
    btn.appendChild(icon);
    btn.addEventListener("click", function () {
      var infoDlg = document.getElementById("losses-info-dialog");
      if (infoDlg) openDialogEl(infoDlg);
    });
    return btn;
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
      var rowNone = el("div", "gem-loss-status-row");
      var noneLost = el("p", "gem-loss-ok");
      var icNone = el("i", "fi fi-rr-check");
      icNone.setAttribute("aria-hidden", "true");
      noneLost.append(icNone, document.createTextNode("No points were lost, well done!"));
      rowNone.append(noneLost, makeLossesInfoButton());
      bodyEl.appendChild(rowNone);
      return;
    }

    var nonBeetle = Boolean(losses.has_non_beetle);
    var nounSingle = nonBeetle ? "item" : "beetle";
    var nounPlural = nonBeetle ? "items" : "beetles";

    if (lostTotal <= 0 && wrongTotal <= 0) {
      var rowOk = el("div", "gem-loss-status-row");
      var ok = el("p", "gem-loss-ok");
      var ic = el("i", "fi fi-rr-check");
      ic.setAttribute("aria-hidden", "true");
      ok.append(ic, document.createTextNode("Nothing lost: every checked " + nounSingle + " was fully correct."));
      rowOk.append(ok, makeLossesInfoButton());
      bodyEl.appendChild(rowOk);
      return;
    }

    if (lostTotal <= 0 && wrongTotal > 0) {
      var rowMissed = el("div", "gem-loss-status-row");
      rowMissed.append(
        el(
          "p",
          "gem-sub",
          "No points were deducted, though " + formatNum(wrongTotal) + " checked " +
          (wrongTotal === 1 ? nounSingle + " was" : nounPlural + " were") + " missed."
        ),
        makeLossesInfoButton()
      );
      bodyEl.appendChild(rowMissed);
      return;
    }

    var lostModes = modeRows.filter(function (m) {
      return (Number(m.lost) || 0) > 0;
    });
    if (!lostModes.length) {
      var rowEmpty = el("div", "gem-loss-status-row");
      rowEmpty.append(
        el("p", "gem-sub", "\u2212" + formatPts(lostTotal) + (Math.abs(lostTotal) === 1 ? " pt lost." : " pts lost.")),
        makeLossesInfoButton()
      );
      bodyEl.appendChild(rowEmpty);
      return;
    }

    var sumLost = lostModes.reduce(function (acc, m) {
      return acc + (Number(m.lost) || 0);
    }, 0);

    var card = el("div", "gem-loss-chart");
    card.setAttribute("data-testid", "losses-by-mode");

    var cardHead = el("div", "gem-loss-chart-head");
    cardHead.append(el("span", "gem-loss-chart-label", "Points lost by game mode"), makeLossesInfoButton());
    card.appendChild(cardHead);

    var rowsWrap = el("div", "gem-loss-chart-rows");
    lostModes.forEach(function (m) {
      var mLost = Number(m.lost) || 0;
      var sharePct = (typeof m.share_pct === "number" && m.share_pct > 0)
        ? m.share_pct
        : (sumLost > 0 ? Math.round(100 * mLost / sumLost) : 0);

      var row = el("div", "gem-loss-bar-row");
      if (m.key) row.setAttribute("data-testid", "loss-mode-" + m.key);

      var nameWrap = el("span", "gem-loss-bar-name");
      if (m.icon) {
        var mIcon = el("i", "fi " + m.icon);
        mIcon.setAttribute("aria-hidden", "true");
        nameWrap.appendChild(mIcon);
      }
      nameWrap.appendChild(el("span", "gem-loss-bar-name-text", m.name || ""));

      var valueWrap = el("span", "gem-loss-bar-val");
      valueWrap.append(
        document.createTextNode("\u2212" + formatPts(mLost) + (Math.abs(mLost) === 1 ? " pt " : " pts ")),
        el("span", "gem-loss-bar-share", "(" + formatNum(sharePct) + "%)")
      );

      row.append(nameWrap, valueWrap);
      rowsWrap.appendChild(row);
    });
    card.appendChild(rowsWrap);
    bodyEl.appendChild(card);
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
      openDialogEl(d);
    }

    function closeDialog(d) {
      closeDialogEl(d);
    }

    function isOpen() {
      return Boolean(dlg.open);
    }

    function infoOpen() {
      var infoDlg = document.getElementById("losses-info-dialog");
      return Boolean(infoDlg && infoDlg.open);
    }

    function closeInfo() {
      var infoDlg = document.getElementById("losses-info-dialog");
      closeDialog(infoDlg);
    }

    function lossesOpen() {
      return Boolean(lossDlg && lossDlg.open);
    }

    function closeLosses() {
      closeInfo();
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

    // Capture-phase Escape and Enter inside Session summary modal
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") {
        if (infoOpen()) {
          event.preventDefault();
          event.stopImmediatePropagation();
          closeInfo();
          return;
        }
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
        return;
      }
      if (event.key === "Enter" && !event.metaKey && !event.ctrlKey && !event.altKey && !event.shiftKey) {
        if (!isOpen() || lossesOpen() || infoOpen()) return;
        var active = document.activeElement;
        if (active && typeof active.closest === "function" && active.closest("a[href], #recap-learn")) return;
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

    // Unified goodbye beacon and browser Back guard on standalone shells (game_play manages its own round beacon/Back)
    if (!document.getElementById("game")) {
      window.addEventListener("pagehide", function () {
        if (recapOpened || window.GameSession.isSwitchingMode() || !exitUrl || !navigator.sendBeacon) return;
        var fd = new FormData();
        fd.append("csrfmiddlewaretoken", csrfToken());
        fd.append("since", String(window.GameSession.since()));
        fd.append("beacon", "1");
        navigator.sendBeacon(exitUrl, fd);
      });

      if (window.history && typeof window.history.pushState === "function") {
        var BACK_STATE = { beetleGame: true };
        var backCaught = !!(window.history.state && window.history.state.beetleGame);
        var catchBack = function () {
          if (backCaught) return;
          backCaught = true;
          try {
            window.history.pushState(BACK_STATE, "");
          } catch (_err) {
            /* ignore */
          }
        };
        var closeStandaloneOverlays = function () {
          // Priority 1: single topmost open modal <dialog> (flag modals, lightboxes with their lighting popover, mode picker, info/term/focus dialogs)
          if (window.FlagRoiModal && typeof window.FlagRoiModal.isOpen === "function" && window.FlagRoiModal.isOpen()) {
            window.FlagRoiModal.close();
            return true;
          }
          if (window.FlagFactModal && typeof window.FlagFactModal.isOpen === "function" && window.FlagFactModal.isOpen()) {
            window.FlagFactModal.close();
            return true;
          }
          var ogLb = document.getElementById("og-lightbox");
          if (ogLb && ogLb.open) {
            var ogLbLight = document.getElementById("og-lb-light-panel");
            if (ogLbLight && !ogLbLight.hidden) {
              var ogLbLightBtn = document.getElementById("og-lb-light-toggle");
              if (ogLbLightBtn && typeof ogLbLightBtn.click === "function") ogLbLightBtn.click();
              if (!ogLbLight.hidden) {
                ogLbLight.hidden = true;
                if (ogLbLightBtn) ogLbLightBtn.setAttribute("aria-expanded", "false");
              }
              return true;
            }
            var ogLbClose = ogLb.querySelector ? ogLb.querySelector("[data-og-lightbox-close]") : null;
            if (ogLbClose && typeof ogLbClose.click === "function") ogLbClose.click();
            if (ogLb.open && typeof CustomEvent === "function") {
              document.dispatchEvent(new CustomEvent("game:close-overlays"));
            }
            if (ogLb.open && typeof ogLb.close === "function") ogLb.close();
            return true;
          }
          var mgLb = document.getElementById("mg-lightbox");
          if (mgLb && mgLb.open) {
            var mgLbLight = document.getElementById("mg-lightbox-light-panel");
            if (mgLbLight && !mgLbLight.hidden) {
              var mgLbLightBtn = document.getElementById("mg-lightbox-light-toggle");
              if (mgLbLightBtn && typeof mgLbLightBtn.click === "function") mgLbLightBtn.click();
              if (!mgLbLight.hidden) {
                mgLbLight.hidden = true;
                if (mgLbLightBtn) mgLbLightBtn.setAttribute("aria-expanded", "false");
              }
              return true;
            }
            var mgLbClose = document.getElementById("mg-lightbox-close")
              || (mgLb.querySelector ? mgLb.querySelector("[data-mg='lightbox-close']") : null);
            if (mgLbClose && typeof mgLbClose.click === "function") mgLbClose.click();
            if (mgLb.open && typeof mgLb.close === "function") mgLb.close();
            return true;
          }
          var openDlgs = document.querySelectorAll("dialog[open]");
          for (var i = openDlgs.length - 1; i >= 0; i -= 1) {
            var openDlg = openDlgs[i];
            if (openDlg === dlg || openDlg === lossDlg) continue;
            if (openDlg.id === "mg-previous-dialog" || openDlg.id === "fg-previous-dialog") continue;
            if (typeof openDlg.close === "function") openDlg.close();
            else openDlg.removeAttribute("open");
            return true;
          }

          // Priority 2: single topmost non-dialog overlay (walkthrough/tip, progress popover, or stage/review lighting panel)
          if (document.querySelector("[data-overlay-open]")) {
            if (typeof CustomEvent === "function") {
              document.dispatchEvent(new CustomEvent("game:close-overlays"));
            }
            return true;
          }
          var pop = document.getElementById("progress-pop");
          if (pop && !pop.classList.contains("hidden")) {
            if (window.GameProgressPopover && typeof window.GameProgressPopover.close === "function") {
              window.GameProgressPopover.close();
            }
            if (!pop.classList.contains("hidden")) {
              pop.classList.add("hidden");
              var trig = document.querySelector('[aria-controls="progress-pop"]');
              if (trig) trig.setAttribute("aria-expanded", "false");
            }
            return true;
          }
          var lightPanels = document.querySelectorAll("[data-og-light-panel], [data-mg='light-panel']");
          for (var lpIdx = lightPanels.length - 1; lpIdx >= 0; lpIdx -= 1) {
            var lp = lightPanels[lpIdx];
            if (!lp || lp.hidden || (lp.classList && lp.classList.contains("hidden"))) continue;
            var lightScope = lp.closest ? lp.closest(".og-stage, .mg-photo-wrap, .mg-match-toolbar") : null;
            var lightBtn = lightScope && lightScope.querySelector
              ? lightScope.querySelector("[data-og-light-toggle], [data-mg='light-toggle']")
              : null;
            if (lightBtn && typeof lightBtn.click === "function") lightBtn.click();
            if (!lp.hidden) {
              lp.hidden = true;
              if (lightBtn) lightBtn.setAttribute("aria-expanded", "false");
            }
            return true;
          }

          // Priority 3: open full-viewport Previous round page
          var prevIds = ["mg-previous-dialog", "fg-previous-dialog"];
          for (var pIdx = 0; pIdx < prevIds.length; pIdx += 1) {
            var prevEl = document.getElementById(prevIds[pIdx]);
            if (!prevEl) continue;
            if (prevEl.tagName === "DIALOG" && prevEl.open && typeof prevEl.close === "function") {
              prevEl.close();
              return true;
            }
            if (!prevEl.hidden && !(prevEl.classList && prevEl.classList.contains("hidden"))) {
              var doneBtn = prevEl.querySelector
                ? prevEl.querySelector("[data-mg-previous-done], [data-fg-previous-done], button[id$='-previous-done']")
                : null;
              if (doneBtn && typeof doneBtn.click === "function") doneBtn.click();
              else prevEl.hidden = true;
              return true;
            }
          }
          var ogReview = document.getElementById("og-review");
          if (ogReview && !ogReview.hidden) {
            var ogReturn = ogReview.querySelector ? ogReview.querySelector("[data-og-review-return]") : null;
            if (ogReturn && typeof ogReturn.click === "function") ogReturn.click();
            else ogReview.hidden = true;
            return true;
          }
          return false;
        };
        ["click", "keydown"].forEach(function (type) {
          document.addEventListener(type, catchBack, true);
        });
        window.addEventListener("popstate", function (event) {
          if (event && event.state && event.state.beetleGame) return;
          backCaught = false;
          if (isOpen()) {
            if (infoOpen()) { catchBack(); closeInfo(); return; }
            if (lossesOpen()) { catchBack(); closeLosses(); return; }
            if (homeLink && typeof homeLink.click === "function") {
              homeLink.click();
            } else {
              window.location.assign("/game/");
            }
            return;
          }
          catchBack();
          if (closeStandaloneOverlays()) return;
          open({
            onConfetti: function () {
              if (window.GameConfetti && typeof window.GameConfetti.burst === "function") {
                window.GameConfetti.burst();
              }
            },
          });
        });
      }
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
