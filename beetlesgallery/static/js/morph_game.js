// Morphology game frontend (templates/beetles/morph_game.html and includes).
// Handles tap-to-pin coordinate conversion (PAD = 0.25), smooth zoom/spotlight, progressive crop upgrades,
// lighting controls, Match the Beetle 2x2 selection, Focus modal synced with /game/api/prefs/ & /game/api/taxa/,
// Lightbox inspection, live reward toasts, and flag submission.
(function () {
    "use strict";

    var root = document.getElementById("morph-game");
    var card = document.getElementById("mg-card");
    if (!root || !card) {
        return;
    }

    var statsEl = document.getElementById("mg-stats");
    var toasts = document.getElementById("mg-toasts");
    var filterForm = document.getElementById("mg-filter-form");
    var inputSubmode = document.getElementById("mg-input-submode");
    var inputRegion = document.getElementById("mg-input-region");
    var inputGroup = document.getElementById("mg-input-group");
    var focusBtn = document.getElementById("mg-focus-btn");
    var focusLabelEl = document.getElementById("mg-focus-label");
    var lightbox = document.getElementById("mg-lightbox");
    var lightboxImg = document.getElementById("mg-lightbox-img");
    var lightboxTitle = document.getElementById("mg-lightbox-title");
    var reportDialog = document.getElementById("mg-report-dialog");
    var reportForm = document.getElementById("mg-report-form");
    var reportRowInput = document.getElementById("mg-report-row-id");
    var reportSlotInput = document.getElementById("mg-report-slot");
    var reportNoteInput = document.getElementById("mg-report-note");
    var reportErr = document.getElementById("mg-report-error");
    var reportSubmitBtn = document.getElementById("mg-report-submit");

    var shownAt = Date.now();
    var pressed = null;
    var busy = false;
    var reportBusy = false;
    var activeReportTrigger = null;
    var brightness = 100;
    var contrast = 100;
    var resetActiveFocus = function () {};

    function safeSameOriginUrl(raw) {
        if (!raw) {
            return null;
        }
        try {
            var u = new URL(raw, window.location.href);
            if (u.origin === window.location.origin && (u.protocol === "http:" || u.protocol === "https:")) {
                return u.href;
            }
        } catch (e) {
            return null;
        }
        return null;
    }

    function goSameOrigin(targetUrl) {
        var safe = safeSameOriginUrl(targetUrl);
        if (safe) {
            window.location.assign(safe);
        }
    }

    function csrfToken() {
        var inp = root.querySelector("input[name='csrfmiddlewaretoken']");
        if (inp && inp.value) {
            return inp.value;
        }
        var meta = document.querySelector("meta[name='csrf-token']");
        return meta ? meta.getAttribute("content") || "" : "";
    }

    function getCropMetrics(wrap) {
        var pad = parseFloat(wrap && wrap.getAttribute("data-crop-pad") || "0.25");
        if (!isFinite(pad) || pad < 0) {
            pad = 0.25;
        }
        var denom = 1 + 2 * pad;
        return {
            pad: pad,
            start: pad / denom,
            span: 1 / denom,
        };
    }

    function cropToRoi(cx, cy, wrap) {
        var m = getCropMetrics(wrap);
        var rx = (cx - m.start) / m.span;
        var ry = (cy - m.start) / m.span;
        // Clamp safely inside Morph rules PIN_INPUT_MIN..PIN_INPUT_MAX (-0.1..1.1)
        rx = Math.max(-0.08, Math.min(1.08, rx));
        ry = Math.max(-0.08, Math.min(1.08, ry));
        return { x: rx, y: ry };
    }

    function roiToCrop(rx, ry, wrap) {
        var m = getCropMetrics(wrap);
        return {
            cx: m.start + rx * m.span,
            cy: m.start + ry * m.span,
            span: m.span,
        };
    }

    function applyPhotoFilter() {
        if (brightness === 100 && contrast === 100) {
            root.style.removeProperty("--mg-photo-filter");
        } else {
            root.style.setProperty("--mg-photo-filter", "brightness(" + brightness + "%) contrast(" + contrast + "%)");
        }
        card.querySelectorAll("[data-mg='light-toggle']").forEach(function (btn) {
            btn.classList.toggle("is-on", brightness !== 100 || contrast !== 100);
        });
    }

    function resetPhotoFilter() {
        brightness = 100;
        contrast = 100;
        applyPhotoFilter();
        card.querySelectorAll("[data-mg='brightness']").forEach(function (el) { el.value = "100"; });
        card.querySelectorAll("[data-mg='contrast']").forEach(function (el) { el.value = "100"; });
    }

    function upgradeProgressivePhotos(container) {
        container.querySelectorAll("img[data-large]").forEach(function (img) {
            var rawLarge = img.getAttribute("data-large");
            var safeLarge = safeSameOriginUrl(rawLarge);
            img.removeAttribute("data-large");
            if (!safeLarge || safeLarge === img.src) {
                return;
            }
            var loader = new Image();
            loader.decoding = "async";
            loader.onload = function () {
                if (img.isConnected) {
                    img.src = safeLarge;
                }
            };
            loader.src = safeLarge;
        });
    }

    function positionServerPins(container) {
        container.querySelectorAll("[data-roi-x][data-roi-y]").forEach(function (el) {
            var rx = parseFloat(el.getAttribute("data-roi-x"));
            var ry = parseFloat(el.getAttribute("data-roi-y"));
            if (!isFinite(rx) || !isFinite(ry)) {
                return;
            }
            var wrap = el.closest("[data-mg='photo-wrap']");
            var pos = roiToCrop(rx, ry, wrap);
            el.style.left = (pos.cx * 100).toFixed(3) + "%";
            el.style.top = (pos.cy * 100).toFixed(3) + "%";

            var rAttr = el.getAttribute("data-roi-r");
            if (rAttr !== null) {
                var r = parseFloat(rAttr);
                if (isFinite(r) && r > 0) {
                    var diamPct = (r * 2 * pos.span * 100).toFixed(3) + "%";
                    el.style.width = diamPct;
                    el.style.height = diamPct;
                }
            }
        });
    }

    function updateAnswerButton(form) {
        if (!form) {
            return;
        }
        var submitBtn = form.querySelector("[data-testid='mg-answer']");
        if (!submitBtn) {
            return;
        }
        var hasPick = Boolean(form.querySelector("input[name='pick']:checked"));
        var wrap = form.querySelector("[data-mg='photo-wrap']");
        var needsPin = wrap && wrap.getAttribute("data-needs-pin") === "1";
        var pinX = form.querySelector("[data-mg='pin-x']");
        var pinY = form.querySelector("[data-mg='pin-y']");
        var hasPin = !needsPin || Boolean(pinX && pinX.value !== "" && pinY && pinY.value !== "");
        submitBtn.disabled = !(hasPick && hasPin);
    }

    function resetPinZoom(wrap) {
        if (!wrap) {
            return;
        }
        var canvas = wrap.querySelector("[data-mg='photo-canvas']");
        var resetBtn = wrap.querySelector("[data-mg='reset-zoom']");
        if (canvas) {
            canvas.style.transformOrigin = "50% 50%";
            canvas.style.transform = "";
        }
        if (resetBtn) {
            resetBtn.hidden = true;
        }
    }

    function placePinOnCanvas(wrap, event) {
        if (!wrap || wrap.getAttribute("data-needs-pin") !== "1") {
            return;
        }
        var canvas = wrap.querySelector("[data-mg='photo-canvas']");
        var pinEl = wrap.querySelector("[data-mg='user-pin']");
        var form = wrap.closest("form[data-mg='answer']");
        if (!canvas || !pinEl || !form) {
            return;
        }
        var rect = canvas.getBoundingClientRect();
        if (!rect.width || !rect.height) {
            return;
        }
        var cx = (event.clientX - rect.left) / rect.width;
        var cy = (event.clientY - rect.top) / rect.height;
        var roi = cropToRoi(cx, cy, wrap);
        var snapped = roiToCrop(roi.x, roi.y, wrap);
        var pctX = Math.max(0, Math.min(100, snapped.cx * 100));
        var pctY = Math.max(0, Math.min(100, snapped.cy * 100));

        pinEl.style.left = pctX.toFixed(3) + "%";
        pinEl.style.top = pctY.toFixed(3) + "%";
        pinEl.hidden = false;

        var pinXInput = form.querySelector("[data-mg='pin-x']");
        var pinYInput = form.querySelector("[data-mg='pin-y']");
        if (pinXInput) {
            pinXInput.value = roi.x.toFixed(5);
        }
        if (pinYInput) {
            pinYInput.value = roi.y.toFixed(5);
        }

        // Smooth spotlight zoom around the placed pin
        canvas.style.transformOrigin = pctX.toFixed(2) + "% " + pctY.toFixed(2) + "%";
        canvas.style.transform = "scale(1.75)";
        var resetBtn = wrap.querySelector("[data-mg='reset-zoom']");
        if (resetBtn) {
            resetBtn.hidden = false;
        }

        // Reveal Step 2 and mark Step 1 pinned
        var step1Pill = form.querySelector("[data-mg='step1-pill']");
        if (step1Pill) {
            step1Pill.classList.add("mg-step-pill--done");
            step1Pill.textContent = "Step 1 pinned";
        }
        var step2Wait = form.querySelector("[data-mg='step2-wait']");
        if (step2Wait) {
            step2Wait.hidden = true;
        }
        var step2 = form.querySelector("[data-mg='step2']");
        if (step2) {
            step2.hidden = false;
        }

        updateAnswerButton(form);
    }

    function openLightbox(src, title) {
        if (!lightbox || !lightboxImg) {
            return;
        }
        var safe = safeSameOriginUrl(src);
        if (!safe) {
            return;
        }
        lightboxImg.classList.remove("is-zoomed");
        lightboxImg.src = safe;
        if (lightboxTitle) {
            lightboxTitle.textContent = title || "Inspect specimen";
        }
        if (typeof lightbox.showModal === "function") {
            if (!lightbox.open) {
                lightbox.showModal();
            }
        } else {
            lightbox.setAttribute("open", "");
        }
    }

    function closeLightbox() {
        if (!lightbox) {
            return;
        }
        if (typeof lightbox.close === "function" && lightbox.open) {
            lightbox.close();
        } else {
            lightbox.removeAttribute("open");
        }
    }

    if (lightbox) {
        var lbClose = document.getElementById("mg-lightbox-close");
        var lbCloseBtn = document.getElementById("mg-lightbox-close-btn");
        if (lbClose) {
            lbClose.addEventListener("click", closeLightbox);
        }
        if (lbCloseBtn) {
            lbCloseBtn.addEventListener("click", closeLightbox);
        }
        lightbox.addEventListener("click", function (event) {
            if (event.target === lightbox) {
                closeLightbox();
            }
        });
        if (lightboxImg) {
            lightboxImg.addEventListener("click", function () {
                lightboxImg.classList.toggle("is-zoomed");
            });
        }
    }

    function showReportError(msg) {
        if (!reportErr) {
            return;
        }
        reportErr.textContent = msg || "";
        reportErr.hidden = !msg;
    }

    function closeReportDialog() {
        if (!reportDialog) {
            return;
        }
        if (typeof reportDialog.close === "function" && reportDialog.open) {
            reportDialog.close();
        } else {
            reportDialog.removeAttribute("open");
        }
    }

    function openReportDialog(trigger) {
        if (!reportDialog || !reportForm || !trigger) {
            return;
        }
        var rowId = trigger.getAttribute("data-row-id") || "";
        if (!rowId) {
            var idInput = card.querySelector("input[name='id']");
            rowId = idInput ? idInput.value : "";
        }
        if (!rowId) {
            return;
        }
        var slot = trigger.getAttribute("data-slot") || "0";
        var answered = trigger.getAttribute("data-answered") === "1";

        activeReportTrigger = trigger;
        if (reportRowInput) {
            reportRowInput.value = rowId;
        }
        if (reportSlotInput) {
            reportSlotInput.value = slot;
        }
        if (reportNoteInput) {
            reportNoteInput.value = "";
        }
        showReportError("");

        reportForm.querySelectorAll("[data-review-only]").forEach(function (opt) {
            opt.hidden = !answered;
            var radio = opt.querySelector("input[type='radio']");
            if (radio) {
                radio.disabled = !answered;
                if (!answered) {
                    radio.checked = false;
                }
            }
        });

        var defaultRadio = reportForm.querySelector(
            "label:not([data-review-only]) input[name='reason']:not(:disabled)"
        ) || reportForm.querySelector("input[name='reason']:not(:disabled)");
        if (defaultRadio) {
            defaultRadio.checked = true;
        }

        if (typeof reportDialog.showModal === "function") {
            if (!reportDialog.open) {
                reportDialog.showModal();
            }
        } else {
            reportDialog.setAttribute("open", "");
        }
    }

    function markTriggerFlagged(trigger, slot) {
        var targets = [];
        if (trigger && trigger.isConnected) {
            targets.push(trigger);
        }
        card.querySelectorAll("[data-mg-report-open]").forEach(function (btn) {
            if ((btn.getAttribute("data-slot") || "0") === String(slot) && targets.indexOf(btn) === -1) {
                targets.push(btn);
            }
        });
        targets.forEach(function (btn) {
            btn.disabled = true;
            btn.classList.add("is-flagged");
            btn.setAttribute("title", "Photo flagged");
            btn.setAttribute("aria-label", "Photo flagged");
            var label = btn.querySelector("span");
            if (label) {
                label.textContent = "Flagged";
            }
        });
    }

    if (reportDialog) {
        var reportCloseBtn = document.getElementById("mg-report-close");
        var reportCancelBtn = document.getElementById("mg-report-cancel");
        if (reportCloseBtn) {
            reportCloseBtn.addEventListener("click", closeReportDialog);
        }
        if (reportCancelBtn) {
            reportCancelBtn.addEventListener("click", closeReportDialog);
        }
        reportDialog.addEventListener("click", function (event) {
            if (event.target === reportDialog) {
                closeReportDialog();
            }
        });
    }

    if (reportForm) {
        reportForm.addEventListener("submit", function (event) {
            event.preventDefault();
            if (reportBusy) {
                return;
            }
            var actionUrl = safeSameOriginUrl(
                reportForm.getAttribute("action")
                || (reportDialog && reportDialog.getAttribute("data-report-image-url"))
                || root.getAttribute("data-report-image-url")
                || ""
            );
            if (!actionUrl) {
                showReportError("Unable to submit photo flag right now.");
                return;
            }
            var chosen = reportForm.querySelector("input[name='reason']:checked:not(:disabled)");
            if (!chosen) {
                showReportError("Please choose a reason.");
                return;
            }

            reportBusy = true;
            showReportError("");
            if (reportSubmitBtn) {
                reportSubmitBtn.disabled = true;
            }
            var data = new FormData(reportForm);
            if (!data.get("csrfmiddlewaretoken")) {
                data.set("csrfmiddlewaretoken", csrfToken());
            }
            var sentSlot = reportSlotInput ? reportSlotInput.value : "0";
            var triggerRef = activeReportTrigger;

            fetch(actionUrl, {
                method: "POST",
                body: data,
                credentials: "same-origin",
                headers: { "X-Requested-With": "XMLHttpRequest" },
            }).then(function (response) {
                return response.json().then(function (body) {
                    return { ok: response.ok, body: body || {} };
                });
            }).then(function (res) {
                if (!res.ok) {
                    showReportError(res.body.error || "Could not submit photo flag.");
                    return;
                }
                closeReportDialog();
                if (res.body.advance) {
                    show(res.body);
                    showToast({
                        kind: "notice",
                        title: "Photo flagged",
                        text: "Sent to curators for review. Loaded a new specimen.",
                        icon: "fi-rr-flag",
                    }, 0);
                } else {
                    markTriggerFlagged(triggerRef, res.body.slot !== undefined ? res.body.slot : sentSlot);
                    showToast({
                        kind: "notice",
                        title: "Photo flagged",
                        text: "Sent to curators for review.",
                        icon: "fi-rr-flag",
                    }, 0);
                }
            }).catch(function () {
                showReportError("Could not reach the server. Please try again.");
            }).then(function () {
                reportBusy = false;
                if (reportSubmitBtn) {
                    reportSubmitBtn.disabled = false;
                }
            });
        });
    }

    function showToast(ev, delay) {
        if (!toasts || !ev || !ev.title) {
            return;
        }
        var box = document.createElement("div");
        box.className = "mg-toast mg-toast-" + String(ev.kind || "notice").replace(/[^a-z0-9_-]/gi, "");
        box.setAttribute("role", "status");
        if (ev.colour && /^#[0-9a-fA-F]{3,8}$/.test(ev.colour)) {
            box.style.borderLeftColor = ev.colour;
        }
        if (ev.icon && /^fi-[a-z0-9-]+$/i.test(ev.icon)) {
            var icon = document.createElement("i");
            icon.className = "fi " + ev.icon + " mg-toast-icon";
            icon.setAttribute("aria-hidden", "true");
            if (ev.colour && /^#[0-9a-fA-F]{3,8}$/.test(ev.colour)) {
                icon.style.color = ev.colour;
            }
            box.appendChild(icon);
        }
        var body = document.createElement("div");
        body.className = "mg-toast-body";
        var title = document.createElement("div");
        title.className = "mg-toast-title";
        title.textContent = ev.title;
        body.appendChild(title);
        if (ev.text) {
            var text = document.createElement("div");
            text.className = "mg-toast-text";
            text.textContent = ev.text;
            body.appendChild(text);
        }
        box.appendChild(body);
        var close = document.createElement("button");
        close.type = "button";
        close.className = "mg-toast-close";
        close.setAttribute("aria-label", "Dismiss");
        close.textContent = "\u00d7";
        var dismissed = false;
        function dismiss() {
            if (dismissed) {
                return;
            }
            dismissed = true;
            box.classList.remove("mg-toast-in");
            setTimeout(function () {
                if (box.parentNode) {
                    box.parentNode.removeChild(box);
                }
            }, 260);
        }
        close.addEventListener("click", dismiss);
        box.appendChild(close);
        setTimeout(function () {
            toasts.appendChild(box);
            requestAnimationFrame(function () {
                box.classList.add("mg-toast-in");
            });
            setTimeout(dismiss, 4500);
        }, delay || 0);
    }

    function showEvents(events) {
        if (!Array.isArray(events) || !events.length) {
            return;
        }
        events.forEach(function (ev, idx) {
            showToast(ev, idx * 140);
        });
    }

    function show(body) {
        if (body.card !== undefined) {
            // Card HTML is trusted server-rendered Django template fragment
            card.innerHTML = body.card;
            shownAt = Date.now();
            resetPhotoFilter();
            upgradeProgressivePhotos(card);
            positionServerPins(card);
            if (card.getBoundingClientRect().top < 0) {
                card.scrollIntoView({ block: "start" });
            }
        }
        var statsHtml = body.stats !== undefined ? body.stats : body.stats_html;
        if (typeof statsHtml === "string" && statsEl) {
            statsEl.innerHTML = statsHtml;
        }
        if (body.focus_label !== undefined && focusLabelEl) {
            focusLabelEl.textContent = body.focus_label || "Focus";
            if (focusBtn) {
                focusBtn.classList.toggle("is-active", Boolean(body.focus_label && body.focus_label !== "Focus"));
            }
        }
        if (body.events && body.events.length) {
            showEvents(body.events);
        }
    }

    function makeRetryButton(retryFn) {
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn-secondary mg-tap";
        btn.setAttribute("data-testid", "mg-retry");
        btn.textContent = "Retry";
        btn.addEventListener("click", function () {
            retryFn();
        });
        return btn;
    }

    function fail(form, message, retryFn) {
        var text = message || "Could not reach the server. Please try again.";
        var box = (form && form.querySelector ? form.querySelector(".mg-error") : null) || card.querySelector(".mg-error");
        if (box) {
            box.textContent = "";
            var msg = document.createElement("span");
            msg.textContent = text;
            box.appendChild(msg);
            if (retryFn) {
                var wrap = document.createElement("div");
                wrap.className = "mg-retry-wrap";
                wrap.appendChild(makeRetryButton(retryFn));
                box.appendChild(wrap);
            }
            box.hidden = false;
            return;
        }
        card.textContent = "";
        var panel = document.createElement("div");
        panel.className = "mg-card";
        panel.setAttribute("data-testid", "mg-network-error");
        var p = document.createElement("p");
        p.className = "mg-error";
        p.setAttribute("role", "alert");
        p.textContent = text;
        panel.appendChild(p);
        if (retryFn) {
            var actions = document.createElement("div");
            actions.className = "mg-actions";
            actions.appendChild(makeRetryButton(retryFn));
            panel.appendChild(actions);
        }
        card.appendChild(panel);
    }

    function post(form, extra) {
        var data = new FormData(form);
        Object.keys(extra || {}).forEach(function (name) {
            data.set(name, extra[name]);
        });
        var actionUrl = safeSameOriginUrl(form.action);
        if (!actionUrl) {
            return Promise.reject(new Error("Invalid form action URL"));
        }
        return fetch(actionUrl, {
            method: "POST",
            body: data,
            credentials: "same-origin",
            headers: { "X-Requested-With": "XMLHttpRequest" },
        }).then(function (response) {
            return response.json().then(function (body) {
                body.ok = response.ok;
                body.status = response.status;
                return body;
            });
        });
    }

    function send(form, extra, done) {
        if (busy || !form) {
            return;
        }
        busy = true;
        if (window.setTabLoading) {
            window.setTabLoading(true);
        }
        card.setAttribute("aria-busy", "true");
        if (form.setAttribute) {
            form.setAttribute("aria-busy", "true");
        }
        function retry() {
            send(form, extra, done);
        }
        post(form, extra).then(function (body) {
            if (body.ok) {
                done(body);
            } else {
                fail(form, body.error, body.status >= 500 ? retry : null);
            }
        }).catch(function () {
            fail(form, "", retry);
        }).then(function () {
            busy = false;
            if (window.setTabLoading) {
                window.setTabLoading(false);
            }
            card.removeAttribute("aria-busy");
            if (form.removeAttribute) {
                form.removeAttribute("aria-busy");
            }
        });
    }

    function requestNextCard(extra) {
        if (!filterForm) {
            return;
        }
        send(filterForm, extra || {}, show);
    }

    function syncFocusButtonLabel(regionVal, regionText, focusObj) {
        if (!focusLabelEl || !focusBtn) {
            return;
        }
        var parts = [];
        if (regionVal && regionText) {
            parts.push(regionText);
        }
        if (focusObj && focusObj.value) {
            parts.push(focusObj.value);
        }
        focusLabelEl.textContent = parts.length ? parts.join(" \u00b7 ") : "Focus";
        focusBtn.classList.toggle("is-active", parts.length > 0);
    }

    function isTyping(target) {
        if (!target) {
            return false;
        }
        if (target.isContentEditable) {
            return true;
        }
        var tag = target.tagName;
        if (tag === "TEXTAREA" || tag === "SELECT") {
            return true;
        }
        if (tag === "INPUT") {
            var type = (target.type || "text").toLowerCase();
            return type !== "radio" && type !== "checkbox" && type !== "button" && type !== "submit";
        }
        return false;
    }

    function isInteractive(target) {
        if (!target) {
            return false;
        }
        if (target.isContentEditable) {
            return true;
        }
        var tag = target.tagName;
        return tag === "A" || tag === "BUTTON" || tag === "SUMMARY" || tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
    }

    // Delegated click handler inside #morph-game
    root.addEventListener("click", function (event) {
        // 1. Mode bar switching (matches fact_game.js)
        var modeBtn = event.target.closest ? event.target.closest("[data-mg-mode]") : null;
        if (modeBtn) {
            event.preventDefault();
            var modeKey = modeBtn.getAttribute("data-mg-mode");
            var unlocked = modeBtn.getAttribute("data-unlocked") === "1";
            var lockMsg = modeBtn.getAttribute("data-lock") || "";
            if (!unlocked) {
                showToast({ kind: "lock", title: "Locked", text: lockMsg, icon: "fi-rr-lock" }, 0);
                return;
            }
            var playUrl = root.getAttribute("data-play-url") || "";
            var prefsEndpoint = safeSameOriginUrl(root.getAttribute("data-prefs-url") || "");
            var canChoose = modeBtn.getAttribute("data-choose") === "1" || modeKey === "both";
            if (!canChoose || !prefsEndpoint) {
                goSameOrigin(playUrl);
                return;
            }
            fetch(prefsEndpoint, {
                method: "POST",
                credentials: "same-origin",
                headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken() },
                body: JSON.stringify({ play_mode: modeKey }),
            }).then(function () {
                goSameOrigin(playUrl);
            }).catch(function () {
                goSameOrigin(playUrl);
            });
            return;
        }

        // 2. Sub-mode segmented buttons
        var subBtn = event.target.closest ? event.target.closest("[data-mg-submode]") : null;
        if (subBtn) {
            event.preventDefault();
            var val = subBtn.getAttribute("data-mg-submode") || "";
            if (inputSubmode) {
                inputSubmode.value = val;
            }
            root.querySelectorAll("[data-mg-submode]").forEach(function (btn) {
                var active = btn === subBtn;
                btn.classList.toggle("mg-submode-active", active);
                btn.setAttribute("aria-pressed", active ? "true" : "false");
            });
            requestNextCard({ submode: val });
            return;
        }

        // 3. Lightbox zoom trigger (must stop propagation inside Match the Beetle <label>)
        var zoomBtn = event.target.closest ? event.target.closest("[data-mg='zoom-open']") : null;
        if (zoomBtn) {
            event.preventDefault();
            event.stopPropagation();
            openLightbox(zoomBtn.getAttribute("data-zoom-src"), zoomBtn.getAttribute("data-zoom-label"));
            return;
        }

        // 3b. Photo flag dialog trigger (must stop propagation inside Match the Beetle <label>)
        var reportBtn = event.target.closest ? event.target.closest("[data-mg-report-open]") : null;
        if (reportBtn) {
            event.preventDefault();
            event.stopPropagation();
            if (!reportBtn.disabled) {
                openReportDialog(reportBtn);
            }
            return;
        }

        // 4. Reset pin zoom
        var resetZoomBtn = event.target.closest ? event.target.closest("[data-mg='reset-zoom']") : null;
        if (resetZoomBtn) {
            event.preventDefault();
            resetPinZoom(resetZoomBtn.closest("[data-mg='photo-wrap']"));
            return;
        }

        // 5. Lighting toggle & reset
        var lightToggle = event.target.closest ? event.target.closest("[data-mg='light-toggle']") : null;
        if (lightToggle) {
            event.preventDefault();
            var scope = lightToggle.closest(".mg-photo-wrap, .mg-match-toolbar") || card;
            var panel = scope.querySelector("[data-mg='light-panel']");
            if (panel) {
                panel.hidden = !panel.hidden;
                lightToggle.setAttribute("aria-expanded", String(!panel.hidden));
            }
            return;
        }
        var lightReset = event.target.closest ? event.target.closest("[data-mg='light-reset']") : null;
        if (lightReset) {
            event.preventDefault();
            resetPhotoFilter();
            return;
        }

        // 6. Clear focus from empty card
        var clearFocusBtn = event.target.closest ? event.target.closest("[data-mg='clear-focus']") : null;
        if (clearFocusBtn) {
            event.preventDefault();
            if (inputRegion) inputRegion.value = "";
            if (inputGroup) inputGroup.value = "";
            if (inputSubmode) inputSubmode.value = "";
            root.querySelectorAll("[data-mg-submode]").forEach(function (btn) {
                var isAll = (btn.getAttribute("data-mg-submode") || "") === "";
                btn.classList.toggle("mg-submode-active", isAll);
                btn.setAttribute("aria-pressed", isAll ? "true" : "false");
            });
            var regionSel = document.getElementById("mg-focus-region");
            if (regionSel) regionSel.value = "";
            resetActiveFocus();
            syncFocusButtonLabel("", "", null);
            requestNextCard({ submode: "", region: "", group: "" });
            return;
        }

        // 7. Tap-to-pin on the specimen photo canvas
        var canvas = event.target.closest ? event.target.closest("[data-mg='photo-canvas']") : null;
        if (canvas && !event.target.closest("button")) {
            var photoWrap = canvas.closest("[data-mg='photo-wrap']");
            if (photoWrap && photoWrap.getAttribute("data-needs-pin") === "1") {
                event.preventDefault();
                placePinOnCanvas(photoWrap, event);
                return;
            }
        }

        var submitter = event.target.closest ? event.target.closest("button[type='submit']") : null;
        pressed = submitter || null;
    });

    // Lighting range sliders
    root.addEventListener("input", function (event) {
        var target = event.target;
        if (!target || !target.getAttribute) {
            return;
        }
        var kind = target.getAttribute("data-mg");
        if (kind === "brightness") {
            brightness = parseInt(target.value, 10) || 100;
            applyPhotoFilter();
        } else if (kind === "contrast") {
            contrast = parseInt(target.value, 10) || 100;
            applyPhotoFilter();
        }
    });

    // Radio selection changes
    root.addEventListener("change", function (event) {
        var target = event.target;
        if (target && target.name === "pick" && target.form) {
            var elseBox = target.form.querySelector("[data-mg='else']");
            if (elseBox) {
                elseBox.hidden = target.value !== "none" && target.value !== "no";
            }
            updateAnswerButton(target.form);
        }
    });

    // Form submissions (answer, next, flag)
    root.addEventListener("submit", function (event) {
        var form = event.target;
        var kind = form.getAttribute ? form.getAttribute("data-mg") : "";
        if (!kind) {
            return;
        }
        event.preventDefault();
        if (kind === "answer") {
            var extra = { seconds: String(Math.round((Date.now() - shownAt) / 1000)) };
            var by = event.submitter || pressed;
            if (by && by.name) {
                extra[by.name] = by.value;
            } else {
                var chosen = form.querySelector("input[name='pick']:checked");
                if (!chosen) {
                    return;
                }
                var wrap = form.querySelector("[data-mg='photo-wrap']");
                var needsPin = wrap && wrap.getAttribute("data-needs-pin") === "1";
                var pinX = form.querySelector("[data-mg='pin-x']");
                if (needsPin && (!pinX || pinX.value === "")) {
                    return;
                }
            }
            send(form, extra, show);
        } else if (kind === "flag") {
            send(form, {}, function (body) {
                var box = form.closest("[data-mg='flag-box']");
                if (box) {
                    if (typeof body.flag === "string") {
                        box.innerHTML = body.flag;
                    } else {
                        box.textContent = "";
                        var note = document.createElement("p");
                        note.className = "mg-hint";
                        note.setAttribute("data-testid", "mg-flagged");
                        note.textContent = body.message || "Thank you. Your flag has been sent to the curators.";
                        box.appendChild(note);
                    }
                }
            });
        } else if (kind === "next") {
            requestNextCard();
        } else {
            send(form, {}, show);
        }
        pressed = null;
    });

    // Keyboard shortcuts
    document.addEventListener("keydown", function (event) {
        var focusDlg = document.getElementById("mg-focus-dialog");
        var infoDlg = document.getElementById("mg-info-dialog");
        if (
            (focusDlg && focusDlg.open)
            || (infoDlg && infoDlg.open)
            || (lightbox && lightbox.open)
            || (reportDialog && reportDialog.open)
        ) {
            return;
        }
        if (busy || event.ctrlKey || event.metaKey || event.altKey) {
            return;
        }
        var target = event.target;
        var answerForm = card.querySelector("form[data-mg='answer']");
        if (answerForm) {
            if (isTyping(target)) {
                return;
            }
            var key = event.key.toLowerCase();
            if (key === "s") {
                var skipBtn = answerForm.querySelector("[data-testid='mg-skip']");
                if (skipBtn) {
                    event.preventDefault();
                    pressed = skipBtn;
                    send(answerForm, { seconds: String(Math.round((Date.now() - shownAt) / 1000)), pick: "skip" }, show);
                    pressed = null;
                }
            } else if (/^[1-9]$/.test(key)) {
                var step2 = answerForm.querySelector("[data-mg='step2']");
                if (!step2 || !step2.hidden) {
                    var radios = answerForm.querySelectorAll("input[name='pick']");
                    var idx = parseInt(key, 10) - 1;
                    if (radios[idx]) {
                        event.preventDefault();
                        radios[idx].checked = true;
                        radios[idx].dispatchEvent(new Event("change", { bubbles: true }));
                    }
                }
            } else if (event.key === "Enter") {
                var submitBtn = answerForm.querySelector("[data-testid='mg-answer']");
                if (submitBtn && !submitBtn.disabled && (!isInteractive(target) || (target.tagName === "INPUT" && target.type === "radio"))) {
                    event.preventDefault();
                    send(answerForm, { seconds: String(Math.round((Date.now() - shownAt) / 1000)) }, show);
                }
            }
            return;
        }
        var nextBtn = card.querySelector("[data-testid='mg-next']");
        if (nextBtn && (event.key === "Enter" || event.key === " ") && !isInteractive(target)) {
            event.preventDefault();
            requestNextCard();
        }
    });

    // Focus modal (Body part + Taxon focus synced with /game/api/taxa/ & /game/api/prefs/)
    var focusDialog = document.getElementById("mg-focus-dialog");
    if (focusBtn && focusDialog) {
        var ranksDataEl = document.getElementById("mg-focus-ranks-data");
        var activeDataEl = document.getElementById("mg-active-focus-data");
        var focusRanks = [];
        try { focusRanks = ranksDataEl ? JSON.parse(ranksDataEl.textContent) : []; } catch (e) { focusRanks = []; }
        var activeFocus = null;
        try { activeFocus = activeDataEl ? JSON.parse(activeDataEl.textContent) : null; } catch (e) { activeFocus = null; }
        resetActiveFocus = function () { activeFocus = null; };

        var regionSelect = document.getElementById("mg-focus-region");
        var ranksBox = document.getElementById("mg-focus-ranks");
        var taxonSelect = document.getElementById("mg-focus-taxon");
        var focusErr = document.getElementById("mg-focus-error");
        var applyBtn = document.getElementById("mg-focus-apply");
        var clearBtn = document.getElementById("mg-focus-clear");
        var closeBtn = document.getElementById("mg-focus-close");
        var taxaUrl = safeSameOriginUrl(root.getAttribute("data-taxa-url") || "");
        var prefsUrl = safeSameOriginUrl(root.getAttribute("data-prefs-url") || "");
        var chosenRank = "";

        function showFocusError(msg) {
            if (!focusErr) return;
            focusErr.textContent = msg || "";
            focusErr.hidden = !msg;
        }

        function hasUnlockedRank() {
            return focusRanks.some(function (r) { return Boolean(r && r.unlocked); });
        }

        function loadTaxa(rank, selected) {
            if (!taxonSelect) return;
            taxonSelect.textContent = "";
            taxonSelect.disabled = true;
            showFocusError("");
            if (!rank || !taxaUrl) {
                return;
            }
            fetch(taxaUrl + "?rank=" + encodeURIComponent(rank), { credentials: "same-origin" })
                .then(function (r) { return r.json(); })
                .then(function (data) {
                    var placeholder = document.createElement("option");
                    placeholder.value = "";
                    placeholder.textContent = "All taxa (no taxon filter)";
                    taxonSelect.appendChild(placeholder);
                    (data.options || []).forEach(function (o) {
                        var opt = document.createElement("option");
                        opt.value = opt.textContent = o.value;
                        taxonSelect.appendChild(opt);
                    });
                    taxonSelect.disabled = false;
                    if (selected) {
                        taxonSelect.value = selected;
                    }
                })
                .catch(function () {
                    showFocusError("Could not load taxa list. Please try again.");
                });
        }

        function renderRanks() {
            if (!ranksBox) return;
            ranksBox.textContent = "";
            focusRanks.forEach(function (r) {
                var btn = document.createElement("button");
                btn.type = "button";
                var on = r.rank === chosenRank;
                btn.className = "mg-rank-btn" + (on ? " mg-rank-active" : r.unlocked ? "" : " mg-rank-locked");
                if (r.unlocked) {
                    btn.textContent = r.rank;
                } else {
                    var lock = document.createElement("i");
                    lock.className = "fi fi-rr-lock";
                    lock.setAttribute("aria-hidden", "true");
                    btn.appendChild(lock);
                    btn.appendChild(document.createTextNode(" L" + r.level));
                    btn.title = "Unlocks at level " + r.level;
                }
                btn.addEventListener("click", function () {
                    if (!r.unlocked) {
                        showFocusError("Focus on a " + r.rank + " unlocks at level " + r.level + ".");
                        return;
                    }
                    chosenRank = r.rank;
                    renderRanks();
                    loadTaxa(r.rank, "");
                });
                ranksBox.appendChild(btn);
            });
        }

        function commitFocus(regionVal, rankVal, taxonVal) {
            showFocusError("");
            if (applyBtn) applyBtn.disabled = true;
            if (clearBtn) clearBtn.disabled = true;

            var regionText = "";
            if (regionSelect && regionVal) {
                var selOpt = regionSelect.options[regionSelect.selectedIndex];
                regionText = selOpt ? selOpt.textContent : regionVal;
            }

            function finish(nextFocus) {
                activeFocus = nextFocus;
                var groupVal = (nextFocus && nextFocus.rank && nextFocus.value)
                    ? nextFocus.rank + ":" + nextFocus.value
                    : "";
                if (inputRegion) inputRegion.value = regionVal;
                if (inputGroup) inputGroup.value = groupVal;
                syncFocusButtonLabel(regionVal, regionText, nextFocus);
                if (typeof focusDialog.close === "function" && focusDialog.open) {
                    focusDialog.close();
                } else {
                    focusDialog.removeAttribute("open");
                }
                requestNextCard({ region: regionVal, group: groupVal });
            }

            var wantsTaxonUpdate = hasUnlockedRank() && prefsUrl && (
                (rankVal && taxonVal) ||
                (!taxonVal && activeFocus && activeFocus.rank && activeFocus.value)
            );
            if (!wantsTaxonUpdate) {
                finish(rankVal && taxonVal ? { rank: rankVal, value: taxonVal } : activeFocus);
                if (applyBtn) applyBtn.disabled = false;
                if (clearBtn) clearBtn.disabled = false;
                return;
            }

            var payload = (rankVal && taxonVal)
                ? { focus_rank: rankVal, focus_value: taxonVal }
                : { focus_rank: "" };

            fetch(prefsUrl, {
                method: "POST",
                credentials: "same-origin",
                headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken() },
                body: JSON.stringify(payload),
            }).then(function (res) {
                return res.json().then(function (body) { return { ok: res.ok, body: body }; });
            }).then(function (res) {
                if (!res.ok) {
                    showFocusError((res.body && res.body.error) || "Could not update focus.");
                    return;
                }
                var f = res.body && res.body.prefs && res.body.prefs.focus;
                finish(f && f.rank && f.value ? { rank: f.rank, value: f.value } : null);
            }).catch(function () {
                showFocusError("Could not reach the server. Please try again.");
            }).then(function () {
                if (applyBtn) applyBtn.disabled = false;
                if (clearBtn) clearBtn.disabled = false;
            });
        }

        focusBtn.addEventListener("click", function () {
            if (regionSelect && inputRegion) {
                regionSelect.value = inputRegion.value || "";
            }
            var unlockedRanks = focusRanks.filter(function (r) { return r.unlocked; }).map(function (r) { return r.rank; });
            if (activeFocus && unlockedRanks.indexOf(activeFocus.rank) !== -1) {
                chosenRank = activeFocus.rank;
            } else {
                chosenRank = unlockedRanks[0] || "";
            }
            renderRanks();
            if (chosenRank) {
                loadTaxa(chosenRank, activeFocus && activeFocus.rank === chosenRank ? activeFocus.value : "");
            }
            showFocusError("");
            if (typeof focusDialog.showModal === "function") {
                focusDialog.showModal();
            } else {
                focusDialog.setAttribute("open", "");
            }
        });

        if (applyBtn) {
            applyBtn.addEventListener("click", function () {
                var reg = regionSelect ? regionSelect.value : "";
                var taxVal = taxonSelect && !taxonSelect.disabled ? taxonSelect.value : "";
                commitFocus(reg, taxVal ? chosenRank : "", taxVal);
            });
        }

        if (clearBtn) {
            clearBtn.addEventListener("click", function () {
                if (regionSelect) regionSelect.value = "";
                if (taxonSelect) taxonSelect.value = "";
                commitFocus("", "", "");
            });
        }

        if (closeBtn) {
            closeBtn.addEventListener("click", function () {
                if (typeof focusDialog.close === "function") focusDialog.close();
                else focusDialog.removeAttribute("open");
            });
        }

        focusDialog.addEventListener("click", function (event) {
            if (event.target === focusDialog) {
                if (typeof focusDialog.close === "function") focusDialog.close();
                else focusDialog.removeAttribute("open");
            }
        });
    }

    // Load the first Morphology question card on page ready
    requestNextCard();
})();
