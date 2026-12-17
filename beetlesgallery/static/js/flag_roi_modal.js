/* Canonical reusable ROI / image flag modal controller.
   Shared by specimen detail, Classifier, classic game, round review, Orientation, and Morphology. */
(function () {
  "use strict";

  var DEFAULT_TITLE = "Flag photo for curators";

  function csrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (meta && meta.content) return meta.content;
    var inp = document.querySelector('input[name="csrfmiddlewaretoken"]');
    if (inp && inp.value) return inp.value;
    var staging = document.cookie.match(/(?:^|;\s*)staging_csrftoken=([^;]+)/);
    if (staging) return decodeURIComponent(staging[1]);
    var match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  function safeSameOriginUrl(raw) {
    if (!raw) return null;
    try {
      var parsed = new URL(String(raw), window.location.href);
      if (parsed.origin === window.location.origin && (parsed.protocol === "http:" || parsed.protocol === "https:")) {
        return parsed.href;
      }
    } catch (_err) {
      return null;
    }
    return null;
  }

  function init() {
    var dlg = document.getElementById("flag-roi-dialog");
    var form = document.getElementById("flag-roi-form");
    if (!dlg || !form) return;

    var titleEl = document.getElementById("flag-roi-title-text");
    var noteEl = document.getElementById("flag-roi-note");
    var errorEl = document.getElementById("flag-roi-error");
    var submitBtn = document.getElementById("flag-roi-submit");

    var activeOpts = null;
    var submitting = false;
    var previousFocus = null;

    function isOpen() {
      return Boolean(dlg.open);
    }

    function showError(msg) {
      if (!errorEl) return;
      errorEl.textContent = msg || "";
      errorEl.hidden = !msg;
    }

    function setSubmitting(on) {
      submitting = Boolean(on);
      if (typeof window.setTabLoading === "function") {
        window.setTabLoading(submitting);
      }
      if (!submitBtn) return;
      submitBtn.disabled = submitting;
      var existing = submitBtn.querySelector("[data-flag-roi-spinner]");
      if (submitting) {
        submitBtn.setAttribute("aria-busy", "true");
        if (!existing) {
          var sp = document.createElement("span");
          sp.className = "loading-spinner loading-spinner-sm loading-spinner-current";
          sp.setAttribute("data-flag-roi-spinner", "1");
          sp.setAttribute("aria-hidden", "true");
          submitBtn.insertBefore(sp, submitBtn.firstChild);
        }
      } else {
        submitBtn.removeAttribute("aria-busy");
        if (existing && existing.parentNode) {
          existing.parentNode.removeChild(existing);
        }
      }
    }

    function close(opts) {
      var restoreFocus = !opts || opts.restoreFocus !== false;
      var onClose = activeOpts && typeof activeOpts.onClose === "function" ? activeOpts.onClose : null;
      if (typeof dlg.close === "function") {
        if (dlg.open) dlg.close();
      } else {
        dlg.removeAttribute("open");
      }
      activeOpts = null;
      if (restoreFocus && previousFocus && previousFocus.isConnected && !previousFocus.disabled) {
        try {
          previousFocus.focus();
        } catch (_err) {
          /* ignore focus restore failure */
        }
      }
      previousFocus = null;
      if (onClose) onClose();
    }

    function open(opts) {
      opts = opts || {};
      var safeUrl = safeSameOriginUrl(opts.url);
      if (!safeUrl || submitting) return;

      previousFocus = document.activeElement;
      activeOpts = {
        url: safeUrl,
        payload: opts.payload && typeof opts.payload === "object" ? opts.payload : {},
        contentType: opts.contentType || "json",
        includeWrongName: Boolean(opts.includeWrongName),
        onSuccess: typeof opts.onSuccess === "function" ? opts.onSuccess : null,
        onClose: typeof opts.onClose === "function" ? opts.onClose : null,
      };

      if (titleEl) {
        titleEl.textContent = opts.title || DEFAULT_TITLE;
      }
      if (noteEl) {
        noteEl.value = "";
      }
      showError("");

      var includeWrongName = activeOpts.includeWrongName;
      form.querySelectorAll("[data-review-only]").forEach(function (opt) {
        opt.hidden = !includeWrongName;
        var radio = opt.querySelector('input[type="radio"]');
        if (radio) {
          radio.disabled = !includeWrongName;
          if (!includeWrongName) {
            radio.checked = false;
          }
        }
      });

      var selectedRadio = null;
      if (opts.defaultReason) {
        var candidates = form.querySelectorAll('input[type="radio"][name="reason"]:not(:disabled)');
        for (var i = 0; i < candidates.length; i += 1) {
          if (candidates[i].value === String(opts.defaultReason)) {
            selectedRadio = candidates[i];
            break;
          }
        }
      }
      if (!selectedRadio) {
        selectedRadio = form.querySelector('input[type="radio"][name="reason"]:not(:disabled)');
      }
      if (selectedRadio) {
        selectedRadio.checked = true;
      }

      if (typeof dlg.showModal === "function") {
        if (!dlg.open) dlg.showModal();
      } else {
        dlg.setAttribute("open", "");
      }

      if (selectedRadio) {
        selectedRadio.focus();
      }
    }

    function isFormContentType(ct) {
      var val = String(ct || "").toLowerCase();
      return val === "form" || val.indexOf("application/x-www-form-urlencoded") === 0 || val.indexOf("multipart/form-data") === 0;
    }

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      if (submitting || !activeOpts) return;

      var chosen = form.querySelector('input[type="radio"][name="reason"]:checked:not(:disabled)');
      if (!chosen) {
        showError("Please choose a reason.");
        return;
      }

      var reason = chosen.value;
      var note = noteEl ? noteEl.value.trim() : "";
      var token = csrfToken();
      var reqUrl = activeOpts.url;
      var extraPayload = activeOpts.payload || {};
      var useForm = isFormContentType(activeOpts.contentType);
      var onSuccess = activeOpts.onSuccess;

      var headers = {
        "X-CSRFToken": token,
        "X-Requested-With": "XMLHttpRequest",
      };
      var body;

      if (useForm) {
        var params = new URLSearchParams();
        Object.keys(extraPayload).forEach(function (key) {
          var v = extraPayload[key];
          if (v !== undefined && v !== null) {
            params.set(key, String(v));
          }
        });
        params.set("reason", reason);
        params.set("note", note);
        if (token) {
          params.set("csrfmiddlewaretoken", token);
        }
        headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8";
        body = params.toString();
      } else {
        var jsonBody = {};
        Object.keys(extraPayload).forEach(function (key) {
          jsonBody[key] = extraPayload[key];
        });
        jsonBody.reason = reason;
        jsonBody.note = note;
        headers["Content-Type"] = "application/json";
        body = JSON.stringify(jsonBody);
      }

      setSubmitting(true);
      showError("");

      fetch(reqUrl, {
        method: "POST",
        credentials: "same-origin",
        headers: headers,
        body: body,
      })
        .then(function (res) {
          return res.json().catch(function () { return {}; }).then(function (data) {
            return { ok: res.ok, status: res.status, data: data || {} };
          });
        })
        .then(function (result) {
          if (!result.ok) {
            showError((result.data && result.data.error) || "Could not submit flag. Please try again.");
            return;
          }
          var prevEl = previousFocus;
          close({ restoreFocus: false });
          if (onSuccess) {
            onSuccess(result.data, { reason: reason, note: note, payload: extraPayload });
          }
          if ((!document.activeElement || document.activeElement === document.body) && prevEl && prevEl.isConnected && !prevEl.disabled) {
            try {
              prevEl.focus();
            } catch (_err) {
              /* ignore focus restore failure */
            }
          }
        })
        .catch(function () {
          showError("Could not reach the server. Please try again.");
        })
        .then(function () {
          setSubmitting(false);
        });
    });

    dlg.addEventListener("click", function (event) {
      if (event.target === dlg || (event.target.closest && event.target.closest("[data-flag-roi-close]"))) {
        event.preventDefault();
        event.stopPropagation();
        if (!submitting) close();
      }
    });

    dlg.addEventListener("cancel", function (event) {
      event.preventDefault();
      if (!submitting) close();
    });

    // Capture-phase Escape: closes only this modal so underlying game shells or lightboxes stay open.
    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape" || !isOpen()) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      if (!submitting) close();
    }, true);

    window.FlagRoiModal = {
      open: open,
      close: close,
      isOpen: isOpen,
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
