// Morphology game frontend (templates/beetles/morph_game.html and includes).
// Full-viewport play shell: server-preloaded first card, background next-card prefetch (AbortController +
// monotonic generation + bounded img.decode() cache), single-tap toggleable pin placement (PAD = 0.25),
// smooth pan & zoom (wheel, pinch, drag, resize re-clamp), lighting controls (card + lightbox), Morphology Picker
// adaptive multi-select grids (4, 6, or 9 tiles), Focus modal synced with /game/api/prefs/ & /game/api/taxa/, Lightbox inspection,
// on-demand morphology term definitions, in-game photo flagging, History stats modal, live goal/level bar,
// game_play.html keyboard shortcuts + desktop-only .kbd caps, live reward toasts, and fact flag submission.
(function () {
    "use strict";

    var root = document.getElementById("morph-game");
    if (!root) {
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

    var card = document.getElementById("mg-card");
    var stage = document.getElementById("mg-stage");
    var statsEl = document.getElementById("mg-stats");
    var toasts = document.getElementById("mg-toasts");
    var filterForm = document.getElementById("mg-filter-form");
    var inputSubmode = document.getElementById("mg-input-submode");
    var inputRegion = document.getElementById("mg-input-region");
    var inputGroup = document.getElementById("mg-input-group");
    var focusBtn = document.getElementById("mg-focus-btn");
    var focusLabelEl = document.getElementById("mg-focus-label");
    var goalChip = document.getElementById("mg-goal-chip");
    var goalFlame = document.getElementById("mg-goal-flame");
    var goalText = document.getElementById("mg-goal-text");
    var levelBar = document.getElementById("mg-level-bar");
    var historyBtn = document.getElementById("mg-history-btn");
    var historyDialog = document.getElementById("mg-history-dialog");
    var lightbox = document.getElementById("mg-lightbox");
    var lightboxViewport = document.getElementById("mg-lightbox-viewport");
    var lightboxCanvas = document.getElementById("mg-lightbox-canvas");
    var lightboxImg = document.getElementById("mg-lightbox-img");
    var lightboxTitle = document.getElementById("mg-lightbox-title");
    var lightboxReset = document.getElementById("mg-lightbox-reset");
    var lightboxFlagBtn = document.getElementById("mg-lightbox-flag");
    var lightboxLightPanel = document.getElementById("mg-lightbox-light-panel");
    var lightboxLightToggle = document.getElementById("mg-lightbox-light-toggle");
    var reportDialog = document.getElementById("mg-report-dialog");
    var reportForm = document.getElementById("mg-report-form");
    var reportRowInput = document.getElementById("mg-report-row-id");
    var reportSlotInput = document.getElementById("mg-report-slot");
    var reportNoteInput = document.getElementById("mg-report-note");
    var reportErr = document.getElementById("mg-report-error");
    var reportSubmitBtn = document.getElementById("mg-report-submit");
    var termDialog = document.getElementById("mg-term-dialog");
    var termList = document.getElementById("mg-term-list");

    var pathname = (window.location && window.location.pathname) || "";
    var routeSubmode = /\/morphology\/locate\/?$/i.test(pathname)
        ? "locate"
        : (/\/morphology\/pair\/?$/i.test(pathname) ? "match" : "");

    var ZOOM_STEP = 2.5;
    var ZOOM_MAX = 5;
    var DRAG_SLOP = 5;
    var TAP_MS = 300;
    var PIN_TOGGLE_PX = 24;
    var MASH_GUARD_MS = 400;
    var DECODED_MAX = 48;
    var zoomEase = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    var lightboxZoom = null;

    var shownAt = Date.now();
    var readyAt = Date.now() + MASH_GUARD_MS;
    var pressed = null;
    var busy = false;
    var reportBusy = false;
    var activeReportTrigger = null;
    var activeLightboxSlot = null;
    var brightness = 100;
    var contrast = 100;
    var resetActiveFocus = function () {};

    var prefetchGen = 0;
    var prefetchedBody = null;
    var prefetchedPromise = null;
    var prefetchAbort = null;
    var decoded = new Map();

    // Scroll active Morphology tab into view on desktop and mobile so it is never clipped
    var activeModeTab = root.querySelector(".mg-mode-active");
    if (activeModeTab && typeof activeModeTab.scrollIntoView === "function") {
        try {
            activeModeTab.scrollIntoView({ inline: "center", block: "nearest" });
        } catch (err) {
            activeModeTab.scrollIntoView();
        }
    }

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

    function streakStep(days) {
        var d = Number(days) || 0;
        if (d >= 100) return "excellent";
        if (d >= 30) return "great";
        if (d >= 14) return "good";
        if (d >= 7) return "decent";
        if (d >= 3) return "fair";
        return "none";
    }

    function updateProgressBar(prog) {
        if (!prog) {
            return;
        }
        var today = Number(prog.today);
        var goal = Number(prog.goal);
        var streak = Number(prog.streak) || 0;
        var step = prog.streak_step || streakStep(streak);
        var lit = Boolean(prog.goal_met || (goal > 0 && today >= goal));

        if (goalText && isFinite(today) && isFinite(goal)) {
            goalText.textContent = String(today) + " today \u00b7 goal " + String(goal);
        }
        if (goalFlame) {
            goalFlame.className = "fi fi-rr-flame scale-" + step;
        }
        if (goalChip) {
            Array.prototype.slice.call(goalChip.classList).forEach(function (cls) {
                if (cls.indexOf("scale-") === 0) {
                    goalChip.classList.remove(cls);
                }
            });
            goalChip.classList.toggle("mg-goal-met", lit);
            if (lit) {
                goalChip.classList.add("scale-chip-" + step);
                if (step === "excellent") {
                    goalChip.classList.add("scale-glow");
                }
            }
            var chk = goalChip.querySelector(".mg-goal-check");
            if (chk) {
                chk.hidden = !lit;
            }
            if (isFinite(today) && isFinite(goal)) {
                goalChip.title = streak + "-day streak. " + today + " of " + goal + " today." + (lit ? " Today's goal done!" : "");
            }
        }
        if (levelBar && typeof prog.level_pct === "number") {
            var pct = Math.max(0, Math.min(100, prog.level_pct));
            levelBar.style.width = pct + "%";
        }
    }

    function setButtonBusy(btn, on) {
        if (!btn || !btn.isConnected) {
            return;
        }
        var existing = btn.querySelector("[data-mg-spinner]");
        if (on) {
            btn.setAttribute("aria-busy", "true");
            if (!existing) {
                var sp = document.createElement("span");
                sp.className = "loading-spinner loading-spinner-sm loading-spinner-current";
                sp.setAttribute("data-mg-spinner", "1");
                sp.setAttribute("aria-hidden", "true");
                btn.insertBefore(sp, btn.firstChild);
            }
        } else {
            btn.removeAttribute("aria-busy");
            if (existing && existing.parentNode) {
                existing.parentNode.removeChild(existing);
            }
        }
    }

    function clearPrefetch() {
        prefetchGen += 1;
        if (prefetchAbort) {
            try {
                prefetchAbort.abort();
            } catch (e) { /* ignore */ }
            prefetchAbort = null;
        }
        prefetchedBody = null;
        prefetchedPromise = null;
    }

    // Bounded decoded image cache calling img.decode() off the main thread (matches game_play.html)
    function loadDecoded(rawUrl) {
        var safe = safeSameOriginUrl(rawUrl);
        if (!safe) {
            return Promise.resolve(null);
        }
        if (decoded.has(safe)) {
            var hit = decoded.get(safe);
            decoded.delete(safe);
            decoded.set(safe, hit);
            return hit;
        }
        var img = new Image();
        img.decoding = "async";
        var p = new Promise(function (resolve) {
            img.onload = function () {
                var done = typeof img.decode === "function" ? img.decode().catch(function () {}) : Promise.resolve();
                done.then(function () { resolve(img); });
            };
            img.onerror = function () {
                decoded.delete(safe);
                resolve(null);
            };
        });
        img.src = safe;
        decoded.set(safe, p);
        if (decoded.size > DECODED_MAX) {
            var oldest = decoded.keys().next().value;
            decoded.delete(oldest);
        }
        return p;
    }

    function warmCardImages(html) {
        if (!html || typeof DOMParser !== "function") {
            return;
        }
        try {
            var doc = new DOMParser().parseFromString(html, "text/html");
            doc.querySelectorAll("img[src]").forEach(function (img) {
                var smallUrl = img.getAttribute("src");
                if (smallUrl) {
                    loadDecoded(smallUrl);
                }
                var largeUrl = img.getAttribute("data-large");
                if (largeUrl && largeUrl !== smallUrl) {
                    loadDecoded(largeUrl);
                }
            });
        } catch (e) { /* ignore parse errors */ }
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
        // Clamp to match server morph_game_rules.in_roi_bounds (-0.05..1.05)
        rx = Math.max(-0.05, Math.min(1.05, rx));
        ry = Math.max(-0.05, Math.min(1.05, ry));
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
        root.querySelectorAll("[data-mg='light-toggle']").forEach(function (btn) {
            btn.classList.toggle("is-on", brightness !== 100 || contrast !== 100);
        });
        root.querySelectorAll("[data-mg='brightness']").forEach(function (el) {
            if (String(el.value) !== String(brightness)) {
                el.value = String(brightness);
            }
        });
        root.querySelectorAll("[data-mg='contrast']").forEach(function (el) {
            if (String(el.value) !== String(contrast)) {
                el.value = String(contrast);
            }
        });
    }

    function resetPhotoFilter() {
        brightness = 100;
        contrast = 100;
        applyPhotoFilter();
    }

    function upgradeProgressivePhotos(container) {
        if (!container) {
            return;
        }
        container.querySelectorAll("img[data-large]").forEach(function (img) {
            var rawLarge = img.getAttribute("data-large");
            var safeLarge = safeSameOriginUrl(rawLarge);
            img.removeAttribute("data-large");
            if (!safeLarge || safeLarge === img.src) {
                return;
            }
            loadDecoded(safeLarge).then(function (loaded) {
                if (loaded && img.isConnected) {
                    img.src = safeLarge;
                }
            });
        });
    }

    function syncMatchCanvasAspect(canvasEl) {
        if (!canvasEl || canvasEl.style.aspectRatio) {
            return;
        }
        var img = canvasEl.querySelector("img");
        if (!img) {
            return;
        }
        function applyAr() {
            if (img.naturalWidth > 0 && img.naturalHeight > 0) {
                canvasEl.style.aspectRatio = String(img.naturalWidth) + " / " + String(img.naturalHeight);
            }
        }
        if (img.complete && img.naturalWidth > 0) {
            applyAr();
        } else {
            img.addEventListener("load", applyAr, { once: true });
        }
    }

    function positionServerPins(container) {
        if (!container) {
            return;
        }
        container.querySelectorAll(".mg-match-canvas").forEach(syncMatchCanvasAspect);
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
                    // Keep spotlight ring circular on non-square crops via CSS aspect-ratio: 1
                    if (el.classList.contains("mg-pin-spotlight")) {
                        el.style.height = "auto";
                    } else {
                        el.style.height = diamPct;
                    }
                }
            }
        });
    }

    function syncNotVisibleSlots(form) {
        if (!form) {
            return;
        }
        var hiddenInput = form.querySelector("[data-mg='not-visible-slots']");
        if (!hiddenInput) {
            return;
        }
        var slots = [];
        form.querySelectorAll(".mg-match-tile.is-not-visible").forEach(function (tile) {
            var slotAttr = tile.getAttribute("data-slot");
            if (slotAttr !== null && /^\d+$/.test(slotAttr)) {
                slots.push(parseInt(slotAttr, 10));
            }
        });
        slots.sort(function (a, b) { return a - b; });
        hiddenInput.value = slots.join(",");
    }

    function setTileNotVisible(tile, on) {
        if (!tile) {
            return;
        }
        var form = tile.closest("form[data-mg='answer']");
        tile.classList.toggle("is-not-visible", Boolean(on));
        var nvBtn = tile.querySelector("[data-mg-tile-nv]");
        if (nvBtn) {
            nvBtn.classList.toggle("is-active", Boolean(on));
            nvBtn.setAttribute("aria-pressed", on ? "true" : "false");
            nvBtn.setAttribute("title", on ? "Restore photo" : "Feature not visible in this photo");
        }
        var badge = tile.querySelector("[data-mg-nv-badge]");
        if (badge) {
            badge.hidden = !on;
        }
        if (on) {
            var cb = tile.querySelector("input[name='pick_slots']");
            if (cb && cb.checked) {
                cb.checked = false;
            }
        }
        syncNotVisibleSlots(form);
        updateAnswerButton(form);
    }

    function updateAnswerButton(form) {
        if (!form) {
            return;
        }
        var submitBtn = form.querySelector("[data-testid='mg-answer']");
        if (!submitBtn) {
            return;
        }
        if (form.getAttribute("data-format") === "match_beetle") {
            var checkedTiles = form.querySelectorAll("input[name='pick_slots']:checked").length;
            var noneMatch = form.querySelector("[data-mg='none-match']");
            var hasMultiPick = checkedTiles > 0 || Boolean(noneMatch && noneMatch.checked);
            submitBtn.disabled = !hasMultiPick;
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

    // Smooth pan & zoom matching game_play.html's makeZoomable (wheel 1x-5x, two-finger pinch, drag pan, resize clamp)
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

        function onResize() {
            if (!viewport.isConnected) {
                window.removeEventListener("resize", onResize);
                window.removeEventListener("orientationchange", onResize);
                return;
            }
            measure();
            if (z > 1) {
                update(false);
            }
        }
        window.addEventListener("resize", onResize);
        window.addEventListener("orientationchange", onResize);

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

        // Compute ROI coordinates from the transformed image rect (exact at any zoom/pan)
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
        if (!container) {
            return;
        }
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

    function findReportTriggerForSlot(slot) {
        if (!card) {
            return null;
        }
        var wanted = slot !== null && slot !== undefined && slot !== "" ? String(slot) : "0";
        var btns = card.querySelectorAll("[data-mg-report-open]:not(:disabled)");
        for (var i = 0; i < btns.length; i += 1) {
            if ((btns[i].getAttribute("data-slot") || "0") === wanted) {
                return btns[i];
            }
        }
        return btns[0] || null;
    }

    function closeLightboxLightPanel() {
        if (lightboxLightPanel && !lightboxLightPanel.hidden) {
            lightboxLightPanel.hidden = true;
            if (lightboxLightToggle) {
                lightboxLightToggle.setAttribute("aria-expanded", "false");
            }
            return true;
        }
        return false;
    }

    function openLightbox(src, title, slot) {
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
        closeLightboxLightPanel();
        activeLightboxSlot = slot !== undefined && slot !== null ? String(slot) : "0";
        lightboxImg.src = safe;
        if (lightboxTitle) {
            lightboxTitle.textContent = title || "Inspect specimen";
        }
        if (lightboxFlagBtn) {
            var matchingTrigger = findReportTriggerForSlot(activeLightboxSlot);
            lightboxFlagBtn.hidden = !matchingTrigger;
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
        closeLightboxLightPanel();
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
        if (lightboxFlagBtn) {
            lightboxFlagBtn.addEventListener("click", function () {
                var trig = findReportTriggerForSlot(activeLightboxSlot);
                closeLightbox();
                if (trig) {
                    openReportDialog(trig);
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

    function openHistoryDialog() {
        if (!historyDialog) {
            return;
        }
        if (typeof historyDialog.showModal === "function") {
            if (!historyDialog.open) {
                historyDialog.showModal();
            }
        } else {
            historyDialog.setAttribute("open", "");
        }
    }

    function closeHistoryDialog() {
        if (!historyDialog) {
            return;
        }
        if (typeof historyDialog.close === "function" && historyDialog.open) {
            historyDialog.close();
        } else {
            historyDialog.removeAttribute("open");
        }
    }

    if (historyBtn && historyDialog) {
        historyBtn.addEventListener("click", openHistoryDialog);
        var histClose = document.getElementById("mg-history-close");
        var histCloseBtn = document.getElementById("mg-history-close-btn");
        if (histClose) histClose.addEventListener("click", closeHistoryDialog);
        if (histCloseBtn) histCloseBtn.addEventListener("click", closeHistoryDialog);
        historyDialog.addEventListener("click", function (event) {
            if (event.target === historyDialog) {
                closeHistoryDialog();
            }
        });
    }

    function readCardTerms() {
        if (!card) {
            return [];
        }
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
        if (!rowId && card) {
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
        if (card) {
            card.querySelectorAll("[data-mg-report-open]").forEach(function (btn) {
                if ((btn.getAttribute("data-slot") || "0") === String(slot) && targets.indexOf(btn) === -1) {
                    targets.push(btn);
                }
            });
        }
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
            if (busy || reportBusy) {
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
                setButtonBusy(reportSubmitBtn, true);
            }
            if (window.setTabLoading) {
                window.setTabLoading(true);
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
                    clearPrefetch();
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
                if (window.setTabLoading) {
                    window.setTabLoading(false);
                }
                if (reportSubmitBtn) {
                    setButtonBusy(reportSubmitBtn, false);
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

    function post(form, extra, signal) {
        var data = new FormData(form);
        Object.keys(extra || {}).forEach(function (name) {
            data.set(name, extra[name]);
        });
        var actionUrl = safeSameOriginUrl(form.action);
        if (!actionUrl) {
            return Promise.reject(new Error("Invalid form action URL"));
        }
        var fetchOpts = {
            method: "POST",
            body: data,
            credentials: "same-origin",
            headers: { "X-Requested-With": "XMLHttpRequest" },
        };
        if (signal) {
            fetchOpts.signal = signal;
        }
        return fetch(actionUrl, fetchOpts).then(function (response) {
            return response.json().then(function (body) {
                body.ok = response.ok;
                body.status = response.status;
                return body;
            });
        });
    }

    function prefetchNext() {
        if (!filterForm) {
            return;
        }
        clearPrefetch();
        var gen = prefetchGen;
        var ctrl = typeof AbortController === "function" ? new AbortController() : null;
        prefetchAbort = ctrl;
        prefetchedPromise = post(filterForm, {}, ctrl ? ctrl.signal : null).then(function (body) {
            if (gen === prefetchGen && body && body.ok && body.card !== undefined) {
                prefetchedBody = body;
                warmCardImages(body.card);
                return body;
            }
            return null;
        }).catch(function () {
            return null;
        }).then(function (result) {
            if (gen === prefetchGen) {
                prefetchedPromise = null;
                prefetchAbort = null;
            }
            return result;
        });
    }

    function show(body) {
        if (body.card !== undefined && card) {
            // Card HTML is trusted server-rendered Django template fragment
            card.innerHTML = body.card;
            shownAt = Date.now();
            readyAt = shownAt + MASH_GUARD_MS;
            resetPhotoFilter();
            upgradeProgressivePhotos(card);
            positionServerPins(card);
            initCardZoomables(card);
            if (stage && stage.scrollTop > 0) {
                stage.scrollTop = 0;
            }
            if (card.querySelector("[data-mg='next']")) {
                prefetchNext();
            }
        }
        var statsHtml = body.stats !== undefined ? body.stats : body.stats_html;
        if (typeof statsHtml === "string" && statsEl) {
            statsEl.innerHTML = statsHtml;
        }
        if (body.focus_label !== undefined && focusLabelEl) {
            var isFocused = Boolean(body.focus_label && body.focus_label !== "Focus");
            focusLabelEl.textContent = body.focus_label || "Focus";
            if (focusBtn) {
                focusBtn.classList.toggle("is-active", isFocused);
            }
        }
        if (body.progress) {
            updateProgressBar(body.progress);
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
        var box = (form && form.querySelector ? form.querySelector(".mg-error") : null) || (card && card.querySelector(".mg-error"));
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
        if (!card) {
            return;
        }
        card.textContent = "";
        var panel = document.createElement("div");
        panel.className = "mg-card mg-empty-card";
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

    function send(form, extra, done, triggerBtn) {
        if (busy || !form) {
            return;
        }
        busy = true;
        if (window.setTabLoading) {
            window.setTabLoading(true);
        }
        if (card) {
            card.setAttribute("aria-busy", "true");
        }
        if (form.setAttribute) {
            form.setAttribute("aria-busy", "true");
        }
        setButtonBusy(triggerBtn, true);
        function retry() {
            send(form, extra, done, triggerBtn);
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
            setButtonBusy(triggerBtn, false);
            if (window.setTabLoading) {
                window.setTabLoading(false);
            }
            if (card) {
                card.removeAttribute("aria-busy");
            }
            if (form.removeAttribute) {
                form.removeAttribute("aria-busy");
            }
        });
    }

    function requestNextCard(extra, triggerBtn) {
        if (!filterForm) {
            return;
        }
        clearPrefetch();
        send(filterForm, extra || {}, show, triggerBtn);
    }

    function consumeNext(triggerBtn) {
        if (busy) {
            return;
        }
        if (prefetchedBody) {
            var ready = prefetchedBody;
            clearPrefetch();
            show(ready);
            return;
        }
        if (prefetchedPromise) {
            var pending = prefetchedPromise;
            var gen = prefetchGen;
            busy = true;
            setButtonBusy(triggerBtn, true);
            if (window.setTabLoading) {
                window.setTabLoading(true);
            }
            if (card) {
                card.setAttribute("aria-busy", "true");
            }
            pending.then(function (result) {
                busy = false;
                setButtonBusy(triggerBtn, false);
                if (window.setTabLoading) {
                    window.setTabLoading(false);
                }
                if (card) {
                    card.removeAttribute("aria-busy");
                }
                if (gen !== prefetchGen) {
                    return;
                }
                if (result && result.ok) {
                    clearPrefetch();
                    show(result);
                } else {
                    requestNextCard({}, triggerBtn);
                }
            });
            return;
        }
        requestNextCard({}, triggerBtn);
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
        // 1. Mode bar switching (matches fact_game.js & game_play.html)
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
            if (val === "pair") {
                val = "match";
            }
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

        // 3. Lightbox zoom trigger (must stop propagation inside Morphology Picker <label>)
        var zoomBtn = event.target.closest ? event.target.closest("[data-mg='zoom-open']") : null;
        if (zoomBtn) {
            event.preventDefault();
            event.stopPropagation();
            openLightbox(
                zoomBtn.getAttribute("data-zoom-src"),
                zoomBtn.getAttribute("data-zoom-label"),
                zoomBtn.getAttribute("data-zoom-slot")
            );
            return;
        }

        // 3a. Per-tile Not visible toggle (must stop propagation inside Morphology Picker <label>)
        var tileNvBtn = event.target.closest ? event.target.closest("[data-mg-tile-nv]") : null;
        if (tileNvBtn) {
            event.preventDefault();
            event.stopPropagation();
            var nvTile = tileNvBtn.closest(".mg-match-tile");
            if (nvTile) {
                setTileNotVisible(nvTile, !nvTile.classList.contains("is-not-visible"));
            }
            return;
        }

        // 3b. Photo flag dialog trigger (must stop propagation inside Morphology Picker <label>)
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
            resetPinZoom(resetZoomBtn.closest("[data-mg='photo-wrap'], [data-mg='lightbox-wrap']"));
            return;
        }

        // 5. Lighting toggle & reset (works on card AND inside lightbox)
        var lightToggle = event.target.closest ? event.target.closest("[data-mg='light-toggle']") : null;
        if (lightToggle) {
            event.preventDefault();
            var scope = lightToggle.closest(".mg-photo-wrap, .mg-match-toolbar, .mg-lightbox-body") || card || root;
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

        // 6. Clear focus from empty card (keep dedicated Morpho Locate / Morphology Picker route mode intact)
        var clearFocusBtn = event.target.closest ? event.target.closest("[data-mg='clear-focus']") : null;
        if (clearFocusBtn) {
            event.preventDefault();
            if (inputRegion) inputRegion.value = "";
            if (inputGroup) inputGroup.value = "";
            if (inputSubmode) inputSubmode.value = routeSubmode;
            root.querySelectorAll("[data-mg-submode]").forEach(function (btn) {
                var btnVal = btn.getAttribute("data-mg-submode") || "";
                var isSelected = btnVal === routeSubmode || (routeSubmode === "match" && btnVal === "pair");
                btn.classList.toggle("mg-submode-active", isSelected);
                btn.setAttribute("aria-pressed", isSelected ? "true" : "false");
            });
            var regionSel = document.getElementById("mg-focus-region");
            if (regionSel) regionSel.value = "";
            resetActiveFocus();
            syncFocusButtonLabel("", "", null);
            requestNextCard({ submode: routeSubmode, region: "", group: "" });
            return;
        }

        var submitter = event.target.closest ? event.target.closest("button[type='submit']") : null;
        pressed = submitter || null;
    });

    // Lighting range sliders (card & lightbox stay in sync)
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

    // Selection changes (Morpho Locate radios + Morphology Picker checkboxes & None of the visible beetles match)
    root.addEventListener("change", function (event) {
        var target = event.target;
        if (!target || !target.form) {
            return;
        }
        if (target.name === "pick_slots") {
            if (target.checked) {
                var tile = target.closest ? target.closest(".mg-match-tile") : null;
                if (tile && tile.classList.contains("is-not-visible")) {
                    setTileNotVisible(tile, false);
                }
                var noneMatch = target.form.querySelector("[data-mg='none-match']");
                if (noneMatch && noneMatch.checked) {
                    noneMatch.checked = false;
                }
            }
            updateAnswerButton(target.form);
            return;
        }
        if (target.getAttribute && target.getAttribute("data-mg") === "none-match") {
            if (target.checked) {
                target.form.querySelectorAll("input[name='pick_slots']:checked").forEach(function (cb) {
                    cb.checked = false;
                });
            }
            updateAnswerButton(target.form);
            return;
        }
        if (target.name === "pick") {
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
        var by = event.submitter || pressed;
        if (kind === "answer") {
            if (Date.now() < readyAt) {
                return;
            }
            var extra = { seconds: String(Math.round((Date.now() - shownAt) / 1000)) };
            if (by && by.name) {
                extra[by.name] = by.value;
            } else if (form.getAttribute("data-format") === "match_beetle") {
                syncNotVisibleSlots(form);
                var pickedAny = form.querySelectorAll("input[name='pick_slots']:checked").length > 0;
                var noneMatchInput = form.querySelector("[data-mg='none-match']");
                var noneChecked = Boolean(noneMatchInput && noneMatchInput.checked);
                if (!pickedAny && !noneChecked) {
                    return;
                }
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
            clearPrefetch();
            send(form, extra, show, by || form.querySelector("[data-testid='mg-answer']"));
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
            }, by || form.querySelector("[data-testid='mg-flag-send']"));
        } else if (kind === "next") {
            if (Date.now() < readyAt) {
                return;
            }
            consumeNext(by || form.querySelector("[data-testid='mg-next']"));
        } else {
            clearPrefetch();
            send(form, {}, show, by);
        }
        pressed = null;
    });

    function closeOpenLightPanel() {
        if (!card) {
            return false;
        }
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
        if (!card) {
            return null;
        }
        var activeEl = document.activeElement;
        var activeTile = activeEl && activeEl.closest ? activeEl.closest(".mg-match-tile") : null;
        if (activeTile && card.contains(activeTile)) {
            var activeBtn = activeTile.querySelector(selector);
            if (activeBtn) {
                return activeBtn;
            }
        }
        var checked = card.querySelector(
            "form[data-mg='answer'] input[name='pick_slots']:checked, form[data-mg='answer'] input[type='radio'][name='pick']:checked"
        );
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
        if (answerForm.getAttribute("data-format") === "match_beetle") {
            var boxes = Array.prototype.slice.call(answerForm.querySelectorAll("input[name='pick_slots']"));
            if (!boxes.length) {
                return false;
            }
            var curBox = boxes.indexOf(document.activeElement);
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
            var nextBox = curBox === -1 ? 0 : (curBox + step + boxes.length) % boxes.length;
            boxes[nextBox].focus();
            return true;
        }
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
        var delta = (dir === "up" || dir === "left") ? -1 : 1;
        var nextIdx = cur === -1 ? 0 : Math.max(0, Math.min(radios.length - 1, cur + delta));
        radios[nextIdx].checked = true;
        radios[nextIdx].dispatchEvent(new Event("change", { bubbles: true }));
        return true;
    }

    // Keyboard shortcuts (matching game_play.html KEYS mapping, dialog precedence, and mash guard)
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
                if (!closeLightboxLightPanel()) {
                    closeLightbox();
                }
                return;
            }
            if (historyDialog && historyDialog.open) {
                event.preventDefault();
                closeHistoryDialog();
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
            if (!isTyping(event.target)) {
                var exitBtn = document.getElementById("mg-exit");
                if (exitBtn) {
                    event.preventDefault();
                    exitBtn.click();
                } else {
                    var homeUrl = root.getAttribute("data-home-url") || "";
                    if (homeUrl) {
                        event.preventDefault();
                        goSameOrigin(homeUrl);
                    }
                }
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
            } else if (isKey("light", key) && lightboxLightToggle) {
                event.preventDefault();
                if (!event.repeat) {
                    lightboxLightToggle.click();
                }
            } else if (isKey("report", key) && lightboxFlagBtn && !lightboxFlagBtn.hidden) {
                event.preventDefault();
                if (!event.repeat) {
                    lightboxFlagBtn.click();
                }
            }
            return;
        }
        if (
            (focusDlg && focusDlg.open)
            || (infoDlg && infoDlg.open)
            || (reportDialog && reportDialog.open)
            || (historyDialog && historyDialog.open)
        ) {
            return;
        }
        if (busy || !card) {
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
                    openLightbox(
                        zoomBtn.getAttribute("data-zoom-src"),
                        zoomBtn.getAttribute("data-zoom-label"),
                        zoomBtn.getAttribute("data-zoom-slot")
                    );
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
            var isPicker = answerForm.getAttribute("data-format") === "match_beetle";
            if (/^[1-9]$/.test(key)) {
                var idx = parseInt(key, 10) - 1;
                if (isPicker) {
                    var checkboxes = answerForm.querySelectorAll("input[name='pick_slots']");
                    if (checkboxes[idx]) {
                        event.preventDefault();
                        checkboxes[idx].checked = !checkboxes[idx].checked;
                        checkboxes[idx].dispatchEvent(new Event("change", { bubbles: true }));
                    }
                    return;
                }
                var radios = answerForm.querySelectorAll("input[type='radio'][name='pick']");
                if (radios[idx]) {
                    event.preventDefault();
                    radios[idx].checked = true;
                    radios[idx].dispatchEvent(new Event("change", { bubbles: true }));
                }
                return;
            }
            if (isPicker && key === "0") {
                var noneMatchEl = answerForm.querySelector("[data-mg='none-match']");
                if (noneMatchEl) {
                    event.preventDefault();
                    noneMatchEl.checked = !noneMatchEl.checked;
                    noneMatchEl.dispatchEvent(new Event("change", { bubbles: true }));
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
                    if (!event.repeat && Date.now() >= readyAt) {
                        clearPrefetch();
                        pressed = skipBtn;
                        send(answerForm, { seconds: String(Math.round((Date.now() - shownAt) / 1000)), pick: "skip" }, show, skipBtn);
                        pressed = null;
                    }
                }
                return;
            }
            if (isKey("notVisible", key)) {
                var nvBtn = answerForm.querySelector("[data-testid='mg-not-visible']");
                if (nvBtn && !nvBtn.disabled) {
                    event.preventDefault();
                    if (!event.repeat && Date.now() >= readyAt) {
                        clearPrefetch();
                        pressed = nvBtn;
                        send(answerForm, { seconds: String(Math.round((Date.now() - shownAt) / 1000)), pick: "not_visible" }, show, nvBtn);
                        pressed = null;
                    }
                }
                return;
            }
            if (isKey("next", key)) {
                var isCheckboxTarget = target && target.tagName === "INPUT" && target.type === "checkbox";
                var canSubmitHere = !isInteractive(target)
                    || (target.tagName === "INPUT" && target.type === "radio")
                    || (isCheckboxTarget && key === "Enter");
                if (canSubmitHere) {
                    event.preventDefault();
                    if (!event.repeat && Date.now() >= readyAt) {
                        var submitBtn = answerForm.querySelector("[data-testid='mg-answer']");
                        if (submitBtn && !submitBtn.disabled) {
                            if (isPicker) {
                                syncNotVisibleSlots(answerForm);
                            }
                            clearPrefetch();
                            send(answerForm, { seconds: String(Math.round((Date.now() - shownAt) / 1000)) }, show, submitBtn);
                        }
                    }
                }
            }
            return;
        }

        var nextBtn = card.querySelector("[data-testid='mg-next']");
        if (nextBtn && isKey("next", key) && !isInteractive(target)) {
            event.preventDefault();
            if (!event.repeat && Date.now() >= readyAt) {
                consumeNext(nextBtn);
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

        function capWord(word) {
            var s = String(word || "");
            return s ? s.charAt(0).toUpperCase() + s.slice(1) : "";
        }

        function showFocusError(msg) {
            if (!focusErr) return;
            focusErr.textContent = msg || "";
            focusErr.hidden = !msg;
        }

        function hasUnlockedRank() {
            return focusRanks.some(function (r) { return Boolean(r && r.unlocked); });
        }

        function setTaxonPlaceholder(text) {
            if (!taxonSelect) return;
            taxonSelect.textContent = "";
            var opt = document.createElement("option");
            opt.value = "";
            opt.textContent = text;
            taxonSelect.appendChild(opt);
            taxonSelect.disabled = true;
        }

        function loadTaxa(rank, selected) {
            if (!taxonSelect) return;
            showFocusError("");
            if (!rank || !taxaUrl) {
                var firstLocked = focusRanks.find(function (r) { return r && !r.unlocked; });
                setTaxonPlaceholder(firstLocked ? ("Unlocks at Level " + firstLocked.level) : "All taxa");
                return;
            }
            setTaxonPlaceholder("Loading taxa...");
            fetch(taxaUrl + "?rank=" + encodeURIComponent(rank), { credentials: "same-origin" })
                .then(function (r) { return r.json(); })
                .then(function (data) {
                    taxonSelect.textContent = "";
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
                    setTaxonPlaceholder("All taxa");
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
                var label = capWord(r.rank);
                btn.className = "mg-rank-btn" + (on ? " mg-rank-active" : r.unlocked ? "" : " mg-rank-locked");
                if (r.unlocked) {
                    btn.textContent = label;
                } else {
                    var lock = document.createElement("i");
                    lock.className = "fi fi-rr-lock";
                    lock.setAttribute("aria-hidden", "true");
                    btn.appendChild(lock);
                    btn.appendChild(document.createTextNode(" " + label + " \u00b7 Level " + r.level));
                    btn.title = "Focus on a " + r.rank + " unlocks at Level " + r.level;
                }
                btn.addEventListener("click", function () {
                    if (!r.unlocked) {
                        showFocusError("Focus on a " + r.rank + " unlocks at Level " + r.level + ".");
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
            loadTaxa(chosenRank, activeFocus && activeFocus.rank === chosenRank ? activeFocus.value : "");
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

    // Boot first Morphology card: initialize server-preloaded card directly or fetch if not preloaded
    if (card) {
        if (card.getAttribute("data-mg-preloaded") === "1" && card.querySelector(".mg-card")) {
            shownAt = Date.now();
            readyAt = shownAt + MASH_GUARD_MS;
            upgradeProgressivePhotos(card);
            positionServerPins(card);
            initCardZoomables(card);
            if (card.querySelector("[data-mg='next']")) {
                prefetchNext();
            }
        } else if (filterForm) {
            requestNextCard();
        }
    }
})();
