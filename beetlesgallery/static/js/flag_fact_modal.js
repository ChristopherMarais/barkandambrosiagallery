/* Canonical Flag fact for review modal controller (includes/flag_fact_modal.html).
   Shared across Fact Check (result + review), Morphology game, and Mixed mode. */
(function () {
  "use strict";

  function getCsrfToken(form) {
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (meta && meta.content && meta.content !== "NOTPROVIDED") {
      return meta.content;
    }
    if (form && form.querySelector) {
      var formInput = form.querySelector('input[name="csrfmiddlewaretoken"]');
      if (formInput && formInput.value && formInput.value !== "NOTPROVIDED") {
        return formInput.value;
      }
    }
    var docInput = document.querySelector('input[name="csrfmiddlewaretoken"]');
    if (docInput && docInput.value && docInput.value !== "NOTPROVIDED") {
      return docInput.value;
    }
    var staging = document.cookie.match(/(?:^|;\s*)staging_csrftoken=([^;]+)/);
    if (staging) {
      return decodeURIComponent(staging[1]);
    }
    var cookie = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return cookie ? decodeURIComponent(cookie[1]) : "";
  }

  function safeSameOriginUrl(raw) {
    if (!raw) {
      return "";
    }
    try {
      var u = new URL(raw, window.location.href);
      if (u.origin === window.location.origin && (u.protocol === "http:" || u.protocol === "https:")) {
        return u.href;
      }
    } catch (_err) {
      return "";
    }
    return "";
  }

  function init() {
    var dialog = document.getElementById("flag-fact-dialog");
    var form = document.getElementById("flag-fact-form");
    if (!dialog || !form) {
      return;
    }

    var rowIdInput = document.getElementById("flag-fact-row-id");
    var contextEl = document.getElementById("flag-fact-context");
    var noteInput = document.getElementById("flag-fact-note");
    var errorEl = document.getElementById("flag-fact-error");
    var doneEl = document.getElementById("flag-fact-done");
    var submitBtn = document.getElementById("flag-fact-submit");
    var spinEl = form.querySelector("[data-flag-fact-spin]");
    var cancelBtn = form.querySelector("[data-testid='flag-fact-cancel']");
    var optionsEl = form.querySelector(".ffm-options");
    var fieldEl = form.querySelector(".ffm-field");

    var busy = false;
    var activeUrl = "";
    var activeRowId = "";
    var activeTrigger = null;

    function isOpen() {
      return Boolean(dialog.open);
    }

    function showError(msg) {
      if (!errorEl) {
        return;
      }
      errorEl.textContent = msg || "";
      errorEl.hidden = !msg;
    }

    function showDone(msg) {
      if (!doneEl) {
        return;
      }
      doneEl.textContent = msg || "";
      doneEl.hidden = !msg;
    }

    function setBusy(on) {
      busy = Boolean(on);
      if (submitBtn) {
        submitBtn.disabled = busy;
      }
      if (spinEl) {
        spinEl.hidden = !busy;
      }
      form.setAttribute("aria-busy", busy ? "true" : "false");
    }

    function resetFieldsVisibility(submitted) {
      if (optionsEl) {
        optionsEl.hidden = Boolean(submitted);
      }
      if (fieldEl) {
        fieldEl.hidden = Boolean(submitted);
      }
      if (submitBtn) {
        submitBtn.hidden = Boolean(submitted);
      }
      if (cancelBtn) {
        cancelBtn.textContent = submitted ? "Close" : "Cancel";
      }
    }

    function markButtonFlagged(btn) {
      if (!btn) {
        return;
      }
      btn.disabled = true;
      btn.setAttribute("data-flag-done", "1");
      btn.classList.add("ffm-flagged-btn");
      var label = btn.querySelector("[data-flag-fact-label]");
      if (label) {
        label.textContent = "Flagged for review";
      } else {
        btn.textContent = "Flagged for review";
      }
      btn.setAttribute("aria-label", "Flagged for review");
    }

    function markRowFlagged(url, rowId) {
      if (!rowId) {
        return;
      }
      var targetId = String(rowId);
      var normUrl = safeSameOriginUrl(url);
      document.querySelectorAll("[data-flag-fact-open]").forEach(function (btn) {
        if (String(btn.getAttribute("data-flag-row-id") || "") !== targetId) {
          return;
        }
        var btnUrl = safeSameOriginUrl(btn.getAttribute("data-flag-url") || "");
        if (!normUrl || !btnUrl || btnUrl === normUrl) {
          markButtonFlagged(btn);
        }
      });
    }

    function close() {
      if (typeof dialog.close === "function") {
        if (dialog.open) {
          dialog.close();
        }
      } else {
        dialog.removeAttribute("open");
      }
      if (activeTrigger && activeTrigger.isConnected && !activeTrigger.disabled && typeof activeTrigger.focus === "function") {
        activeTrigger.focus();
      }
    }

    function open(opts) {
      opts = opts || {};
      var safeUrl = safeSameOriginUrl(opts.url || "");
      if (!safeUrl || !opts.rowId) {
        return;
      }
      activeUrl = safeUrl;
      activeRowId = String(opts.rowId);
      activeTrigger = opts.trigger || null;

      form.reset();
      form.action = safeUrl;
      if (rowIdInput) {
        rowIdInput.value = activeRowId;
      }
      if (contextEl) {
        var factText = String(opts.fact || "").trim();
        contextEl.textContent = factText;
        contextEl.hidden = !factText;
      }
      var presetReason = String(opts.reason || "").trim();
      var radios = form.querySelectorAll("input[type='radio'][name='reason']");
      var matchedRadio = null;
      radios.forEach(function (r) {
        r.checked = Boolean(presetReason && r.value === presetReason);
        if (r.checked) {
          matchedRadio = r;
        }
      });
      if (noteInput) {
        noteInput.value = String(opts.note || "").trim();
      }

      showError("");
      showDone("");
      setBusy(false);
      resetFieldsVisibility(false);

      if (typeof dialog.showModal === "function") {
        if (!dialog.open) {
          dialog.showModal();
        }
      } else {
        dialog.setAttribute("open", "");
      }

      var focusTarget = matchedRadio || radios[0] || noteInput;
      if (focusTarget && typeof focusTarget.focus === "function") {
        focusTarget.focus();
      }
    }

    document.addEventListener("click", function (event) {
      var trigger = event.target && event.target.closest ? event.target.closest("[data-flag-fact-open]") : null;
      if (!trigger) {
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      if (trigger.disabled || trigger.getAttribute("data-flag-done") === "1") {
        return;
      }
      open({
        url: trigger.getAttribute("data-flag-url") || "",
        rowId: trigger.getAttribute("data-flag-row-id") || "",
        fact: trigger.getAttribute("data-flag-fact") || "",
        reason: trigger.getAttribute("data-flag-reason") || "",
        note: trigger.getAttribute("data-flag-note") || "",
        trigger: trigger,
      });
    });

    dialog.addEventListener("click", function (event) {
      if (event.target === dialog || (event.target && event.target.closest && event.target.closest("[data-flag-fact-close]"))) {
        event.preventDefault();
        close();
      }
    });

    // Capture-phase Escape closes Flag fact modal first without closing underlying dialogs or exiting the game
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && isOpen()) {
        event.preventDefault();
        event.stopImmediatePropagation();
        close();
      }
    }, true);

    form.addEventListener("change", function () {
      showError("");
    });

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      if (busy) {
        return;
      }
      var chosen = form.querySelector("input[type='radio'][name='reason']:checked");
      if (!chosen) {
        showError("Please say why you are flagging this fact.");
        var firstRadio = form.querySelector("input[type='radio'][name='reason']");
        if (firstRadio) {
          firstRadio.focus();
        }
        return;
      }
      var noteVal = noteInput ? noteInput.value.trim() : "";
      if (chosen.value === "other" && !noteVal) {
        showError("Please explain it in a note.");
        if (noteInput) {
          noteInput.focus();
        }
        return;
      }

      var safeUrl = safeSameOriginUrl(activeUrl || form.action);
      if (!safeUrl) {
        showError("Unable to submit flag.");
        return;
      }

      var token = getCsrfToken(form);
      var data = new FormData();
      data.set("id", activeRowId || (rowIdInput ? rowIdInput.value : ""));
      data.set("reason", chosen.value);
      data.set("text", noteInput ? noteInput.value : "");
      if (token) {
        data.set("csrfmiddlewaretoken", token);
      }

      showError("");
      setBusy(true);
      var headers = {};
      if (token) {
        headers["X-CSRFToken"] = token;
      }

      fetch(safeUrl, {
        method: "POST",
        credentials: "same-origin",
        headers: headers,
        body: data,
      }).then(function (response) {
        return response.json().catch(function () {
          return {};
        }).then(function (body) {
          return { ok: response.ok, status: response.status, body: body };
        });
      }).then(function (res) {
        if (!res.ok) {
          showError((res.body && res.body.error) || "Unable to submit flag.");
          return;
        }
        markRowFlagged(safeUrl, activeRowId);
        if (activeTrigger) {
          markButtonFlagged(activeTrigger);
        }
        resetFieldsVisibility(true);
        showDone("Thank you. This fact has been flagged for curator review.");
        document.dispatchEvent(new CustomEvent("flagfact:submitted", {
          detail: {
            url: safeUrl,
            rowId: activeRowId,
            reason: chosen.value,
            response: res.body,
          },
        }));
      }).catch(function () {
        showError("Could not reach the server. Please try again.");
      }).then(function () {
        setBusy(false);
      });
    });

    window.FlagFactModal = {
      open: open,
      close: close,
      isOpen: isOpen,
      markRowFlagged: markRowFlagged,
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
