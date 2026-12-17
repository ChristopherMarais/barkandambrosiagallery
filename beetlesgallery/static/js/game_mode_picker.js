/* Shared multi-select Game Selection dropdown across game_play, orient_game, morph_game, and fact_game. */
(function () {
  "use strict";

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

  function showLoading(details) {
    if (details) details.classList.add("is-loading");
    if (typeof window.showPageLoading === "function") {
      window.showPageLoading(true);
    } else if (typeof window.setTabLoading === "function") {
      window.setTabLoading(true);
    }
  }

  function hideLoading(details) {
    if (details) details.classList.remove("is-loading");
    if (typeof window.hidePageLoading === "function") {
      window.hidePageLoading();
    } else if (typeof window.setTabLoading === "function") {
      window.setTabLoading(false);
    }
  }

  function navigateTo(url, details) {
    if (!url) return;
    try {
      var target = new URL(url, window.location.href);
      if (target.origin !== window.location.origin) return;
      if (window.GameSession && typeof window.GameSession.markModeSwitch === "function") {
        window.GameSession.markModeSwitch();
      }
      showLoading(details);
      window.location.assign(target.href);
    } catch (_err) {
      hideLoading(details);
    }
  }

  function postPrefs(url, body) {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": csrfToken(),
      },
      body: JSON.stringify(body || {}),
    }).then(function (res) {
      return res.json().catch(function () {
        return {};
      }).then(function (data) {
        return { ok: res.ok, status: res.status, data: data };
      });
    });
  }

  function initPicker(details) {
    var prefsUrl = details.getAttribute("data-prefs-url") || "";
    var mixedUrl = details.getAttribute("data-mixed-url") || "";
    var labelEl = details.querySelector("#gmp-trigger-label");
    var iconEl = details.querySelector("#gmp-trigger-icon");
    var listEl = details.querySelector("[data-testid='gmp-list']");
    var hintEl = details.querySelector("[data-gmp-hint]");
    var applyBtn = details.querySelector("[data-gmp-apply]");
    var selectAllBtn = details.querySelector("[data-gmp-select-all]");

    function setHint(msg) {
      if (!hintEl) return;
      hintEl.textContent = msg || "";
      hintEl.hidden = !msg;
    }

    function checkboxes() {
      return Array.prototype.slice.call(details.querySelectorAll(".gmp-check"));
    }

    function checkedModes() {
      return checkboxes().filter(function (cb) { return cb.checked; }).map(function (cb) { return cb.value; });
    }

    function syncApplyState() {
      var count = checkedModes().length;
      if (applyBtn) applyBtn.disabled = count === 0;
      if (count === 0) setHint("Select at least one game.");
      else if (hintEl && hintEl.textContent === "Select at least one game.") setHint("");
    }

    function updateTrigger(label, icon) {
      if (labelEl && label) labelEl.textContent = label;
      if (iconEl && icon) iconEl.className = "fi " + icon + " gmp-trigger-icon";
    }

    function switchMorphSubmodeInPlace(url) {
      var morphRoot = document.getElementById("morph-game");
      if (!morphRoot || !url) return false;
      try {
        var parsed = new URL(url, window.location.href);
        if (parsed.pathname !== window.location.pathname) return false;
        var sub = (parsed.searchParams.get("submode") || "").toLowerCase();
        if (sub !== "locate" && sub !== "match") return false;
        var subBtn = morphRoot.querySelector('[data-mg-submode="' + sub + '"]');
        if (!subBtn) return false;
        subBtn.click();
        if (window.history && typeof window.history.replaceState === "function") {
          window.history.replaceState(null, "", parsed.pathname + parsed.search);
        }
        updateTrigger(
          sub === "locate" ? "Morphology Map" : "Morphology Picker",
          sub === "locate" ? "fi-rr-marker" : "fi-rr-images"
        );
        details.setAttribute("data-current-mode", sub === "locate" ? "morph_locate" : "morph_pair");
        return true;
      } catch (_err) {
        return false;
      }
    }

    function playSingleMode(key, url, isClassic, chosenLabel, chosenIcon) {
      details.open = false;
      setHint("");
      if (chosenLabel) updateTrigger(chosenLabel, chosenIcon || "");
      if (!isClassic && switchMorphSubmodeInPlace(url)) {
        postPrefs(prefsUrl, { selected_modes: [key] }).catch(function () {});
        return;
      }
      if (!isClassic) {
        var targetUrl = url || mixedUrl;
        try {
          var resolved = new URL(targetUrl, window.location.href);
          if (resolved.pathname === window.location.pathname && resolved.search === window.location.search) {
            postPrefs(prefsUrl, { selected_modes: [key] }).catch(function () {});
            return;
          }
        } catch (_err) {
          /* fall through */
        }
        showLoading(details);
        postPrefs(prefsUrl, { selected_modes: [key] }).catch(function () {}).then(function () {
          navigateTo(targetUrl, details);
        });
        return;
      }
      showLoading(details);
      if (isClassic && typeof window.gameApplyMix === "function") {
        postPrefs(prefsUrl, { selected_modes: [key] }).then(function (res) {
          if (res.ok && res.data && res.data.prefs) {
            syncFromPrefs(res.data.prefs);
            return Promise.resolve(window.gameApplyMix(res.data.prefs)).finally(function () {
              hideLoading(details);
            });
          }
          hideLoading(details);
          setHint((res.data && res.data.error) || "Could not switch game.");
        }).catch(function () {
          navigateTo(mixedUrl, details);
        });
        return;
      }
      postPrefs(prefsUrl, { selected_modes: [key] }).catch(function () {}).then(function () {
        navigateTo(mixedUrl, details);
      });
    }

    function applyMix() {
      var chosen = checkedModes();
      if (!chosen.length) {
        syncApplyState();
        return;
      }
      setHint("");
      details.open = false;
      showLoading(details);
      if (applyBtn) applyBtn.disabled = true;
      postPrefs(prefsUrl, { selected_modes: chosen }).then(function (res) {
        if (applyBtn) applyBtn.disabled = false;
        if (!res.ok) {
          hideLoading(details);
          details.open = true;
          setHint((res.data && res.data.error) || "Could not update game modes.");
          return;
        }
        if (res.data && res.data.prefs) {
          syncFromPrefs(res.data.prefs);
        }
        if (res.data && res.data.redirect_url) {
          if (switchMorphSubmodeInPlace(res.data.redirect_url)) {
            hideLoading(details);
          } else {
            navigateTo(res.data.redirect_url, details);
          }
          return;
        }
        if (typeof window.gameApplyMix === "function" && res.data && res.data.prefs) {
          Promise.resolve(window.gameApplyMix(res.data.prefs)).finally(function () {
            hideLoading(details);
          });
          return;
        }
        navigateTo(mixedUrl, details);
      }).catch(function () {
        hideLoading(details);
        if (applyBtn) applyBtn.disabled = false;
        details.open = true;
        setHint("Network error. Please try again.");
      });
    }

    function syncFromPrefs(p) {
      if (!p) return;
      var currentMode = details.getAttribute("data-current-mode") || "mixed";
      if (currentMode === "mixed" && p.active_label) {
        updateTrigger(p.active_label, p.active_icon || "fi-rr-shuffle");
      }
      if (!Array.isArray(p.mode_catalog) || !listEl) return;
      var checkedSet = new Set(Array.isArray(p.selected_modes) ? p.selected_modes : []);
      p.mode_catalog.forEach(function (m) {
        var row = listEl.querySelector('[data-gmp-mode="' + m.key + '"]');
        if (!row) return;
        var wasLocked = row.hasAttribute("data-gmp-locked");
        if (m.unlocked && wasLocked) {
          row.removeAttribute("data-gmp-locked");
          row.classList.remove("is-locked");
          row.replaceChildren();
          var wrap = document.createElement("label");
          wrap.className = "gmp-check-wrap";
          var cb = document.createElement("input");
          cb.type = "checkbox";
          cb.className = "gmp-check";
          cb.name = "selected_modes";
          cb.value = m.key;
          cb.checked = checkedSet.has(m.key);
          cb.setAttribute("aria-label", "Include " + m.name + " in game modes");
          wrap.appendChild(cb);
          var btn = document.createElement("button");
          btn.type = "button";
          btn.className = "gmp-only-btn";
          btn.setAttribute("data-gmp-only", m.key);
          btn.setAttribute("data-gmp-url", m.url || "");
          btn.setAttribute("data-gmp-classic", m.is_classic ? "1" : "0");
          btn.title = "Play " + m.name + " only";
          var ic = document.createElement("i");
          ic.className = "fi " + m.icon + " gmp-row-icon";
          ic.setAttribute("aria-hidden", "true");
          var nm = document.createElement("span");
          nm.className = "gmp-row-name";
          nm.textContent = m.name;
          btn.append(ic, nm);
          row.append(wrap, btn);
        } else if (m.unlocked) {
          var box = row.querySelector(".gmp-check");
          if (box) box.checked = checkedSet.has(m.key);
        }
      });
      syncApplyState();
    }

    details.addEventListener("change", function (event) {
      if (event.target && event.target.classList.contains("gmp-check")) {
        syncApplyState();
      }
    });

    details.addEventListener("click", function (event) {
      if (event.target.closest("[data-gmp-select-all]")) {
        event.preventDefault();
        checkboxes().forEach(function (cb) { cb.checked = true; });
        setHint("");
        syncApplyState();
        return;
      }
      if (event.target.closest("[data-gmp-apply]")) {
        event.preventDefault();
        applyMix();
        return;
      }
      var onlyBtn = event.target.closest("[data-gmp-only]");
      if (onlyBtn) {
        event.preventDefault();
        var rowEl = onlyBtn.closest("[data-gmp-mode]");
        playSingleMode(
          onlyBtn.getAttribute("data-gmp-only"),
          onlyBtn.getAttribute("data-gmp-url"),
          onlyBtn.getAttribute("data-gmp-classic") === "1",
          rowEl ? rowEl.getAttribute("data-gmp-name") : "",
          rowEl ? rowEl.getAttribute("data-gmp-icon") : ""
        );
        return;
      }
      var lockedBtn = event.target.closest("[data-gmp-lock]");
      if (lockedBtn) {
        event.preventDefault();
        setHint(lockedBtn.getAttribute("data-gmp-lock") || "That mode is locked.");
      }
    });

    // Close when clicking outside or pressing Escape (capture phase so Escape closes menu before page Exit)
    document.addEventListener("pointerdown", function (event) {
      if (details.open && !details.contains(event.target)) {
        details.open = false;
      }
    });

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && details.open) {
        event.preventDefault();
        event.stopImmediatePropagation();
        details.open = false;
        var trig = details.querySelector("summary");
        if (trig) trig.focus();
      }
    }, true);

    // Sync Morphology ?submode=locate|match query parameter on /game/morphology/
    var morphRoot = document.getElementById("morph-game");
    if (morphRoot) {
      try {
        var params = new URLSearchParams(window.location.search);
        var wantedSub = (params.get("submode") || "").toLowerCase();
        var currentSub = (morphRoot.getAttribute("data-submode") || "").toLowerCase();
        if (wantedSub === "locate" || wantedSub === "match") {
          updateTrigger(
            wantedSub === "locate" ? "Morphology Map" : "Morphology Picker",
            wantedSub === "locate" ? "fi-rr-marker" : "fi-rr-images"
          );
          details.setAttribute("data-current-mode", wantedSub === "locate" ? "morph_locate" : "morph_pair");
          if (currentSub !== wantedSub) {
            window.requestAnimationFrame(function () {
              var subBtn = morphRoot.querySelector('[data-mg-submode="' + wantedSub + '"]');
              if (subBtn) subBtn.click();
            });
          }
        }
      } catch (_err) {
        /* ignore */
      }
      morphRoot.addEventListener("click", function (event) {
        var subBtn = event.target.closest ? event.target.closest("[data-mg-submode]") : null;
        if (!subBtn) return;
        var val = (subBtn.getAttribute("data-mg-submode") || "").toLowerCase();
        if (val === "locate") {
          updateTrigger("Morphology Map", "fi-rr-marker");
          details.setAttribute("data-current-mode", "morph_locate");
        } else if (val === "match") {
          updateTrigger("Morphology Picker", "fi-rr-images");
          details.setAttribute("data-current-mode", "morph_pair");
        } else {
          updateTrigger("Morphology", "fi-rr-marker");
          details.setAttribute("data-current-mode", "morph");
        }
      });
    }

    syncApplyState();
    window.GameModePicker = {
      syncFromPrefs: syncFromPrefs,
      updateTrigger: updateTrigger,
    };
  }

  function boot() {
    var details = document.getElementById("game-mode-picker");
    if (details) initPicker(details);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
