// Morphology game frontend (templates/beetles/morph_game.html and includes).
// Handles single-tap toggleable pin placement (PAD = 0.25), smooth pan & zoom (wheel, pinch, drag),
// progressive crop upgrades, lighting controls, Match the Beetle 2x2 selection, Focus modal synced with
// /game/api/prefs/ & /game/api/taxa/, Lightbox inspection, on-demand morphology term definitions,
// in-game photo flagging, live reward toasts, and fact flag submission.
(function () {
    "use strict";

    var root = document.getElementById("morph-game");
    var card = document.getElementById("mg-card");
    if (!root || !card) {
        return;
    }

    // Desktop keyboard shortcut key-cap visibility (matches game_play.html HAS_KEYBOARD)
    var HAS_KEYBOARD = window.matchMedia("(hover: hover) and (pointer: fine)").matches;
    root.classList.toggle("has-kbd", HAS_KEYBOARD);

    var KEYS = {
        up: ["ArrowUp", "w"],
        down: ["ArrowDown", "s"],
        left: ["ArrowLeft", "a"],
        right: ["ArrowRight", "d"],
        next: ["Enter", " "],
        skip: ["Backspace", "Delete", "End", "x"],
        notVisible: ["n"],
        photo: ["Home", "q", "v"],
        light: ["PageUp", "e", "l"],
        report: ["PageDown", "r"],
        terms: ["i"],
    };
    function isKey(name, key) {
        return KEYS[name].indexOf(key) !== -1;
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
    var lightboxViewport = document.getElementById("mg-lightbox-viewport");
    var lightboxCanvas = document.getElementById("mg-lightbox-canvas");
    var lightboxImg = document.getElementById("mg-lightbox-img");
    var lightboxTitle = document.getElementById("mg-lightbox-title");
    var lightboxReset = document.getElementById("mg-lightbox-reset");
    var reportDialog = document.getElementById("mg-report-dialog");
    var reportForm = document.getElementById("mg-report-form");
    var reportRowInput = document.getElementById("mg-report-row-id");
    var reportSlotInput = document.getElementById("mg-report-slot");
    var reportNoteInput = document.getElementById("mg-report-note");
    var reportErr = document.getElementById("mg-report-error");
    var reportSubmitBtn = document.getElementById("mg-report-submit");
    var termDialog = document.getElementById("mg-term-dialog");
    var termList = document.getElementById("mg-term-list");

    var ZOOM_STEP = 2.5;
    var ZOOM_MAX = 5;
    var DRAG_SLOP = 5;
    var TAP_MS = 300;
    var PIN_TOGGLE_PX = 24;
    var zoomEase = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    var lightboxZoom = null;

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
        var wrap = form.querySelector("[data-mg='photo-wrap']");
        var needsPin = wrap && wrap.getAttribute("data-needs-pin") === "1";
        var pinX = form.querySelector("[data-mg='pin-x']");
        var pinY = form.querySelector("[data-mg='pin-y']");
        var hasPin = !needsPin || Boolean(pinX && pinX.value !== "" && pinY && pinY.value !== "");
        var radios = form.querySelectorAll("input[type='radio'][name='pick']");
        var hasPick = radios.length === 0 ? true : Boolean(form.querySelector("input[type='radio'][name='pick']:checked"));
        submitBtn.disabled = !(hasPick && hasPin);
    }

    // Smooth pan & zoom matching game_play.html's makeZoomable (wheel 1x-5x, two-finger pinch, drag pan).
    function makeZoomable(viewport, canvas, opts) {
        opts = opts || {};
        var resetBtn = opts.resetBtn || null;
        var onTap = typeof opts.onTap === "function" ? opts.onTap : null;
        var clickToToggle = Boolean(opts.clickToToggle);

        var z = 1;
        var tx = 0;
        var ty = 0;
        var lastTap = 0;
        var drag = null;
        var pinch = null;
        var moved = false;
        var down = null;
        var geom = null;
        var raf = 0;
        var wheelEnd = null;
        var pointers = new Map();

        function measure() {
            var vr = viewport.getBoundingClientRect();
            var cw = canvas.offsetWidth || vr.width;
            var ch = canvas.offsetHeight || vr.height;
            var ox = canvas.offsetLeft || 0;
            var oy = canvas.offsetTop || 0;
            geom = { left: vr.left, top: vr.top, vw: vr.width, vh: vr.height, cw: cw, ch: ch, ox: ox, oy: oy };
            return geom;
        }

        function local(clientX, clientY) {
            var g = geom || measure();
            return [clientX - g.left - g.ox, clientY - g.top - g.oy];
        }

        function render() {
            raf = 0;
            canvas.style.transform = z > 1 ? "translate3d(" + tx + "px, " + ty + "px, 0) scale(" + z + ")" : "";
            canvas.style.setProperty("--mg-zoom", String(z));
            viewport.classList.toggle("zoomed", z > 1);
            if (resetBtn) {
                resetBtn.hidden = !(z > 1);
            }
        }

        function update(animate) {
            var g = geom || measure();
            if (z <= 1) {
                z = 1;
                tx = 0;
                ty = 0;
            } else {
                var sw = g.cw * z;
                var sh = g.ch * z;
                if (sw <= g.vw) {
                    tx = (g.cw - sw) / 2;
                } else {
                    tx = Math.min(-g.ox, Math.max(g.vw - g.ox - sw, tx));
                }
                if (sh <= g.vh) {
                    ty = (g.ch - sh) / 2;
                } else {
                    ty = Math.min(-g.oy, Math.max(g.vh - g.oy - sh, ty));
                }
            }
            canvas.style.transition = animate && zoomEase ? "transform 0.18s ease-out" : "";
            if (!raf) {
                raf = requestAnimationFrame(render);
            }
        }

        function moving(on) {
            canvas.style.willChange = on ? "transform" : "";
        }

        function zoomAt(nz, cx, cy, animate) {
            nz = Math.min(ZOOM_MAX, Math.max(1, nz));
            tx = cx - (cx - tx) * nz / z;
            ty = cy - (cy - ty) * nz / z;
            z = nz;
            if (z === 1) {
                tx = 0;
                ty = 0;
            }
            update(animate);
        }

        function startDrag(pt) {
            drag = { x: pt[0] - tx, y: pt[1] - ty, sx: pt[0], sy: pt[1] };
        }

        function startPinch() {
            var pts = Array.from(pointers.values());
            var a = pts[0];
            var b = pts[1];
            var mid = local((a[0] + b[0]) / 2, (a[1] + b[1]) / 2);
            pinch = {
                d: Math.hypot(a[0] - b[0], a[1] - b[1]) || 1,
                z: z,
                mx: mid[0],
                my: mid[1],
                tx: tx,
                ty: ty,
            };
            drag = null;
        }

        viewport.addEventListener("dragstart", function (e) {
            e.preventDefault();
        });

        viewport.addEventListener("wheel", function (e) {
            e.preventDefault();
            measure();
            moving(true);
            clearTimeout(wheelEnd);
            wheelEnd = setTimeout(function () {
                if (!pointers.size) {
                    moving(false);
                }
            }, 200);
            var dy = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;
            var factor = Math.min(1.25, Math.max(0.8, Math.exp(-dy * 0.002)));
            var loc = local(e.clientX, e.clientY);
            zoomAt(z * factor, loc[0], loc[1], false);
        }, { passive: false });

        viewport.addEventListener("pointerdown", function (e) {
            if (e.button > 0) {
                return;
            }
            if (e.target && e.target.closest && e.target.closest("button")) {
                return;
            }
            if (!pointers.size) {
                measure();
                moved = false;
                down = [e.clientX, e.clientY];
            }
            pointers.set(e.pointerId, [e.clientX, e.clientY]);
            try {
                viewport.setPointerCapture(e.pointerId);
            } catch (err) {
                // Pointer already released
            }
            if (pointers.size === 2) {
                startPinch();
                moved = true;
            } else if (pointers.size === 1 && z > 1) {
                startDrag([e.clientX, e.clientY]);
            }
            if (pinch || drag) {
                moving(true);
            }
        });

        viewport.addEventListener("pointermove", function (e) {
            if (!pointers.has(e.pointerId)) {
                return;
            }
            pointers.set(e.pointerId, [e.clientX, e.clientY]);
            if (pinch && pointers.size >= 2) {
                var pts = Array.from(pointers.values());
                var a = pts[0];
                var b = pts[1];
                var nz = Math.min(ZOOM_MAX, Math.max(1, pinch.z * Math.hypot(a[0] - b[0], a[1] - b[1]) / pinch.d));
                var mid = local((a[0] + b[0]) / 2, (a[1] + b[1]) / 2);
                z = nz;
                tx = mid[0] - (pinch.mx - pinch.tx) * nz / pinch.z;
                ty = mid[1] - (pinch.my - pinch.ty) * nz / pinch.z;
                if (z === 1) {
                    tx = 0;
                    ty = 0;
                }
                update(false);
            } else if (drag) {
                if (!moved && Math.hypot(e.clientX - drag.sx, e.clientY - drag.sy) > DRAG_SLOP) {
                    moved = true;
                    viewport.classList.add("dragging");
                }
                if (moved) {
                    tx = e.clientX - drag.x;
                    ty = e.clientY - drag.y;
                    update(false);
                }
            } else if (down && !moved && Math.hypot(e.clientX - down[0], e.clientY - down[1]) > DRAG_SLOP) {
                moved = true;
            }
        });

        function onUp(e) {
            if (!pointers.delete(e.pointerId)) {
                return;
            }
            if (pinch && pointers.size === 1) {
                pinch = null;
                if (z > 1) {
                    startDrag(Array.from(pointers.values())[0]);
                }
            }
            if (!pointers.size) {
                drag = null;
                pinch = null;
                viewport.classList.remove("dragging");
                moving(false);
            }
        }

        ["pointerup", "pointercancel", "lostpointercapture"].forEach(function (evName) {
            viewport.addEventListener(evName, onUp);
        });

        viewport.addEventListener("click", function (e) {
            if (e.target && e.target.closest && e.target.closest("button")) {
                return;
            }
            e.preventDefault();
            if (moved) {
                return;
            }
            if (onTap) {
                onTap(e);
                return;
            }
            if (clickToToggle) {
                measure();
                var loc = local(e.clientX, e.clientY);
                zoomAt(z > 1 ? 1 : ZOOM_STEP, loc[0], loc[1], true);
                return;
            }
            var now = Date.now();
            if (now - lastTap < TAP_MS) {
                lastTap = 0;
                measure();
                var dblLoc = local(e.clientX, e.clientY);
                zoomAt(z > 1 ? 1 : ZOOM_STEP, dblLoc[0], dblLoc[1], true);
                return;
            }
            lastTap = now;
        });

        var api = {
            zoomed: function () { return z > 1; },
            reset: function () {
                z = 1;
                tx = 0;
                ty = 0;
                drag = null;
                pinch = null;
                moved = false;
                if (raf) {
                    cancelAnimationFrame(raf);
                    raf = 0;
                }
                canvas.style.transition = "";
                viewport.classList.remove("dragging");
                render();
            },
        };
        viewport._mgZoom = api;
        return api;
    }

    function resetPinZoom(wrap) {
        if (!wrap) {
            return;
        }
        var viewport = wrap.querySelector(".mg-photo-viewport, .mg-lightbox-viewport");
        if (viewport && viewport._mgZoom) {
            viewport._mgZoom.reset();
            return;
        }
        var canvas = wrap.querySelector("[data-mg='photo-canvas'], #mg-lightbox-canvas");
        var resetBtn = wrap.querySelector("[data-mg='reset-zoom']");
        if (canvas) {
            canvas.style.transform = "";
            canvas.style.setProperty("--mg-zoom", "1");
        }
        if (resetBtn) {
            resetBtn.hidden = true;
        }
    }

    function handlePinTap(wrap, event) {
        if (!wrap || wrap.getAttribute("data-needs-pin") !== "1") {
            return;
        }
        var img = wrap.querySelector("[data-mg='photo-img']") || wrap.querySelector("[data-mg='photo-canvas']");
        var pinEl = wrap.querySelector("[data-mg='user-pin']");
        var form = wrap.closest("form[data-mg='answer']");
        if (!img || !pinEl || !form) {
            return;
        }
        var pinXInput = form.querySelector("[data-mg='pin-x']");
        var pinYInput = form.querySelector("[data-mg='pin-y']");

        // Tapping on or near the existing placed pin toggles/removes it
        if (!pinEl.hidden && pinXInput && pinXInput.value !== "" && pinYInput && pinYInput.value !== "") {
            var pinRect = pinEl.getBoundingClientRect();
            var pinCenterX = pinRect.left + pinRect.width / 2;
            var pinCenterY = pinRect.top + pinRect.height / 2;
            if (Math.hypot(event.clientX - pinCenterX, event.clientY - pinCenterY) <= PIN_TOGGLE_PX) {
                pinEl.hidden = true;
                pinXInput.value = "";
                pinYInput.value = "";
                updateAnswerButton(form);
                return;
            }
        }

        // Compute ROI coordinates from the transformed image rect (stays exact at any zoom/pan)
        var rect = img.getBoundingClientRect();
        if (!rect.width || !rect.height) {
            return;
        }
        var cx = (event.clientX - rect.left) / rect.width;
        var cy = (event.clientY - rect.top) / rect.height;
        if (cx < -0.05 || cx > 1.05 || cy < -0.05 || cy > 1.05) {
            return;
        }
        var roi = cropToRoi(cx, cy, wrap);
        var snapped = roiToCrop(roi.x, roi.y, wrap);
        var pctX = Math.max(0, Math.min(100, snapped.cx * 100));
        var pctY = Math.max(0, Math.min(100, snapped.cy * 100));

        pinEl.style.left = pctX.toFixed(3) + "%";
        pinEl.style.top = pctY.toFixed(3) + "%";
        pinEl.hidden = false;

        if (pinXInput) {
            pinXInput.value = roi.x.toFixed(5);
        }
        if (pinYInput) {
            pinYInput.value = roi.y.toFixed(5);
        }

        updateAnswerButton(form);
    }

    function initCardZoomables(container) {
        container.querySelectorAll("[data-mg='photo-wrap']").forEach(function (wrap) {
            var viewport = wrap.querySelector(".mg-photo-viewport");
            var canvas = wrap.querySelector("[data-mg='photo-canvas']");
            if (!viewport || !canvas || viewport._mgZoom) {
                return;
            }
            var resetBtn = wrap.querySelector("[data-mg='reset-zoom']");
            var needsPin = wrap.getAttribute("data-needs-pin") === "1";
            makeZoomable(viewport, canvas, {
                resetBtn: resetBtn,
                onTap: needsPin ? function (ev) { handlePinTap(wrap, ev); } : null,
            });
        });
    }

    function openLightbox(src, title) {
        if (!lightbox || !lightboxImg) {
            return;
        }
        var safe = safeSameOriginUrl(src);
        if (!safe) {
            return;
        }
        if (lightboxZoom) {
            lightboxZoom.reset();
        }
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
        if (lightboxZoom) {
            lightboxZoom.reset();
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
        if (lightboxViewport && lightboxCanvas) {
            lightboxZoom = makeZoomable(lightboxViewport, lightboxCanvas, {
                resetBtn: lightboxReset,
                clickToToggle: true,
            });
        }
        if (lightboxReset) {
            lightboxReset.addEventListener("click", function () {
                if (lightboxZoom) {
                    lightboxZoom.reset();
                }
            });
        }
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
    }

    function readCardTerms() {
        var scriptEl = card.querySelector("#mg-card-terms") || card.querySelector("[data-mg-terms-json] script");
        if (!scriptEl || !scriptEl.textContent) {
            return [];
        }
        try {
            var parsed = JSON.parse(scriptEl.textContent);
            return Array.isArray(parsed) ? parsed : [];
        } catch (err) {
            return [];
        }
    }

    function closeTermDialog() {
        if (!termDialog) {
            return;
        }
        if (typeof termDialog.close === "function" && termDialog.open) {
            termDialog.close();
        } else {
            termDialog.removeAttribute("open");
        }
    }

    function openTermDialog() {
        if (!termDialog || !termList) {
            return;
        }
        var terms = readCardTerms();
        if (!terms.length) {
            return;
        }
        termList.textContent = "";
        terms.forEach(function (entry) {
            if (!entry || !entry.term) {
                return;
            }
            var item = document.createElement("div");
            item.className = "mg-term-item";
            var dt = document.createElement("dt");
            dt.className = "mg-term-dt";
            dt.textContent = entry.term;
            var dd = document.createElement("dd");
            dd.className = "mg-term-dd";
            dd.textContent = entry.definition || "";
            item.appendChild(dt);
            item.appendChild(dd);
            termList.appendChild(item);
        });
        if (typeof termDialog.showModal === "function") {
            if (!termDialog.open) {
                termDialog.showModal();
            }
        } else {
            termDialog.setAttribute("open", "");
        }
    }

    if (termDialog) {
        var termClose = document.getElementById("mg-term-close");
        var termCloseBtn = document.getElementById("mg-term-close-btn");
        if (termClose) {
            termClose.addEventListener("click", closeTermDialog);
        }
        if (termCloseBtn) {
            termCloseBtn.addEventListener("click", closeTermDialog);
        }
        termDialog.addEventListener("click", function (event) {
            if (event.target === termDialog) {
                closeTermDialog();
            }
        });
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
            initCardZoomables(card);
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

        // 3c. On-demand morphology term definitions modal trigger
        var termTrigger = event.target.closest ? event.target.closest("[data-mg-terms-open]") : null;
        if (termTrigger) {
            event.preventDefault();
            event.stopPropagation();
            openTermDialog();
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
                var radios = form.querySelectorAll("input[type='radio'][name='pick']");
                var chosen = form.querySelector("input[type='radio'][name='pick']:checked");
                if (radios.length > 0 && !chosen) {
                    return;
                }
                var wrap = form.querySelector("[data-mg='photo-wrap']");
                var needsPin = wrap && wrap.getAttribute("data-needs-pin") === "1";
                var pinX = form.querySelector("[data-mg='pin-x']");
                var pinY = form.querySelector("[data-mg='pin-y']");
                if (needsPin && (!pinX || pinX.value === "" || !pinY || pinY.value === "")) {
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

    function closeOpenLightPanel() {
        var panel = card.querySelector("[data-mg='light-panel']:not([hidden])");
        if (!panel) {
            return false;
        }
        panel.hidden = true;
        var scope = panel.closest(".mg-photo-wrap, .mg-match-toolbar") || card;
        var toggle = scope.querySelector("[data-mg='light-toggle']");
        if (toggle) {
            toggle.setAttribute("aria-expanded", "false");
        }
        return true;
    }

    function activeTileOrCardButton(selector) {
        var checked = card.querySelector("form[data-mg='answer'] input[type='radio'][name='pick']:checked");
        if (checked) {
            var tile = checked.closest(".mg-match-tile");
            if (tile) {
                var tileBtn = tile.querySelector(selector);
                if (tileBtn) {
                    return tileBtn;
                }
            }
        }
        return card.querySelector(selector);
    }

    function stepRadioChoice(answerForm, dir) {
        var radios = Array.prototype.slice.call(answerForm.querySelectorAll("input[type='radio'][name='pick']"));
        if (!radios.length) {
            return false;
        }
        var cur = -1;
        for (var i = 0; i < radios.length; i += 1) {
            if (radios[i].checked) {
                cur = i;
                break;
            }
        }
        var nextIdx;
        if (answerForm.getAttribute("data-format") === "match_beetle") {
            var grid = answerForm.querySelector(".mg-match-grid");
            var cols = 2;
            if (grid) {
                var tpl = window.getComputedStyle(grid).gridTemplateColumns || "";
                var colCount = tpl.trim() ? tpl.trim().split(/\s+/).length : 2;
                if (colCount > 0) {
                    cols = colCount;
                }
            }
            var step = dir === "left" ? -1 : dir === "right" ? 1 : dir === "up" ? -cols : cols;
            nextIdx = cur === -1 ? 0 : (cur + step + radios.length) % radios.length;
        } else {
            var delta = (dir === "up" || dir === "left") ? -1 : 1;
            nextIdx = cur === -1 ? 0 : Math.max(0, Math.min(radios.length - 1, cur + delta));
        }
        radios[nextIdx].checked = true;
        radios[nextIdx].dispatchEvent(new Event("change", { bubbles: true }));
        return true;
    }

    // Keyboard shortcuts (matching game_play.html KEYS mapping and dialog precedence)
    document.addEventListener("keydown", function (event) {
        var focusDlg = document.getElementById("mg-focus-dialog");
        var infoDlg = document.getElementById("mg-info-dialog");

        if (event.key === "Escape") {
            if (reportDialog && reportDialog.open) {
                event.preventDefault();
                closeReportDialog();
                return;
            }
            if (termDialog && termDialog.open) {
                event.preventDefault();
                closeTermDialog();
                return;
            }
            if (lightbox && lightbox.open) {
                event.preventDefault();
                closeLightbox();
                return;
            }
            if (focusDlg && focusDlg.open) {
                event.preventDefault();
                if (typeof focusDlg.close === "function") focusDlg.close();
                else focusDlg.removeAttribute("open");
                return;
            }
            if (infoDlg && infoDlg.open) {
                event.preventDefault();
                if (typeof infoDlg.close === "function") infoDlg.close();
                else infoDlg.removeAttribute("open");
                return;
            }
            if (closeOpenLightPanel()) {
                event.preventDefault();
                return;
            }
            var exitBtn = document.getElementById("mg-exit");
            if (exitBtn) {
                event.preventDefault();
                exitBtn.click();
            }
            return;
        }

        if (event.ctrlKey || event.metaKey || event.altKey || event.defaultPrevented) {
            return;
        }
        var target = event.target;
        if (isTyping(target)) {
            return;
        }
        if (target && target.tagName === "OPTION") {
            return;
        }
        if (event.key === "Backspace" && (event.shiftKey || (target && target.tagName === "SELECT"))) {
            return;
        }

        var key = event.key.length === 1 ? event.key.toLowerCase() : event.key;

        if (termDialog && termDialog.open) {
            if (isKey("terms", key)) {
                event.preventDefault();
                if (!event.repeat) {
                    closeTermDialog();
                }
            }
            return;
        }
        if (lightbox && lightbox.open) {
            if (isKey("photo", key)) {
                event.preventDefault();
                if (!event.repeat) {
                    closeLightbox();
                }
            }
            return;
        }
        if ((focusDlg && focusDlg.open) || (infoDlg && infoDlg.open) || (reportDialog && reportDialog.open)) {
            return;
        }
        if (busy) {
            return;
        }

        if (isKey("terms", key)) {
            if (readCardTerms().length > 0) {
                event.preventDefault();
                if (!event.repeat) {
                    openTermDialog();
                }
            }
            return;
        }
        if (isKey("photo", key)) {
            var zoomBtn = activeTileOrCardButton("[data-mg='zoom-open']");
            if (zoomBtn) {
                event.preventDefault();
                if (!event.repeat) {
                    openLightbox(zoomBtn.getAttribute("data-zoom-src"), zoomBtn.getAttribute("data-zoom-label"));
                }
            }
            return;
        }
        if (isKey("light", key)) {
            var lightToggle = card.querySelector("[data-mg='light-toggle']");
            if (lightToggle) {
                event.preventDefault();
                if (!event.repeat) {
                    lightToggle.click();
                }
            }
            return;
        }
        if (isKey("report", key)) {
            var reportBtn = activeTileOrCardButton("[data-mg-report-open]:not(:disabled)");
            if (reportBtn) {
                event.preventDefault();
                if (!event.repeat) {
                    openReportDialog(reportBtn);
                }
            }
            return;
        }

        var answerForm = card.querySelector("form[data-mg='answer']");
        if (answerForm) {
            if (/^[1-9]$/.test(key)) {
                var radios = answerForm.querySelectorAll("input[type='radio'][name='pick']");
                var idx = parseInt(key, 10) - 1;
                if (radios[idx]) {
                    event.preventDefault();
                    radios[idx].checked = true;
                    radios[idx].dispatchEvent(new Event("change", { bubbles: true }));
                }
                return;
            }
            var dir = isKey("up", key) ? "up" : isKey("down", key) ? "down" : isKey("left", key) ? "left" : isKey("right", key) ? "right" : "";
            if (dir) {
                if (stepRadioChoice(answerForm, dir)) {
                    event.preventDefault();
                }
                return;
            }
            if (isKey("skip", key)) {
                var skipBtn = answerForm.querySelector("[data-testid='mg-skip']");
                if (skipBtn && !skipBtn.disabled) {
                    event.preventDefault();
                    if (!event.repeat) {
                        pressed = skipBtn;
                        send(answerForm, { seconds: String(Math.round((Date.now() - shownAt) / 1000)), pick: "skip" }, show);
                        pressed = null;
                    }
                }
                return;
            }
            if (isKey("notVisible", key)) {
                var nvBtn = answerForm.querySelector("[data-testid='mg-not-visible']");
                if (nvBtn && !nvBtn.disabled) {
                    event.preventDefault();
                    if (!event.repeat) {
                        pressed = nvBtn;
                        send(answerForm, { seconds: String(Math.round((Date.now() - shownAt) / 1000)), pick: "not_visible" }, show);
                        pressed = null;
                    }
                }
                return;
            }
            if (isKey("next", key)) {
                if (!isInteractive(target) || (target.tagName === "INPUT" && target.type === "radio")) {
                    event.preventDefault();
                    if (!event.repeat) {
                        var submitBtn = answerForm.querySelector("[data-testid='mg-answer']");
                        if (submitBtn && !submitBtn.disabled) {
                            send(answerForm, { seconds: String(Math.round((Date.now() - shownAt) / 1000)) }, show);
                        }
                    }
                }
            }
            return;
        }

        var nextBtn = card.querySelector("[data-testid='mg-next']");
        if (nextBtn && isKey("next", key) && !isInteractive(target)) {
            event.preventDefault();
            if (!event.repeat) {
                requestNextCard();
            }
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
