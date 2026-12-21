// Morphology game frontend (templates/beetles/morph_game.html and includes).
// Full-viewport play shell: server-preloaded first card, background next-card prefetch (AbortController +
// monotonic generation + bounded img.decode() cache), single-tap toggleable pin placement (PAD = 0.25),
// smooth pan & zoom (wheel, pinch, drag, resize re-clamp), lighting controls (card + lightbox), Morphology Picker
// adaptive multi-select grids (4, 6, or 9 tiles), Focus modal synced with /game/api/prefs/ & /game/api/taxa/, Lightbox inspection,
// on-demand morphology term definitions, in-game photo flagging, unified stats popover, live goal/level bar,
// game_play.html keyboard shortcuts + desktop-only .kbd caps, live reward toasts, and fact flag submission.
(function () {
    "use strict";

    // Desktop keyboard shortcut key-cap visibility (matches game_play.html HAS_KEYBOARD)
    var HAS_KEYBOARD = Boolean(window.matchMedia && window.matchMedia("(hover: hover) and (pointer: fine)").matches);
    if (document.body) {
        document.body.classList.toggle("has-kbd", HAS_KEYBOARD);
    }

    var KEYS = {
        up: ["ArrowUp", "w"],
        down: ["ArrowDown", "s"],
        left: ["ArrowLeft", "a"],
        right: ["ArrowRight", "d"],
        next: ["Enter", " "],
        skip: ["Delete", "End", "x"],
        back: ["Backspace", "z"],
        notVisible: ["n"],
        photo: ["Home", "q", "v"],
        light: ["PageUp", "e", "l"],
        report: ["PageDown", "r"],
        terms: ["i"],
    };
    function isKey(name, key) {
        return KEYS[name].indexOf(key) !== -1;
    }

    var ZOOM_STEP = 2.5;
    var ZOOM_MAX = 5;
    var DRAG_SLOP = 5;
    var TAP_MS = 300;
    var PIN_TOGGLE_PX = 24;
    var MASH_GUARD_MS = 400;
    var DECODED_MAX = 48;
    var zoomEase = !(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
    var decoded = new Map();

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

    function readCsrfToken(scope) {
        var inp = scope && scope.querySelector ? scope.querySelector("input[name='csrfmiddlewaretoken']") : null;
        if (inp && inp.value) {
            return inp.value;
        }
        var meta = document.querySelector("meta[name='csrf-token']");
        if (meta && meta.getAttribute("content")) {
            return meta.getAttribute("content");
        }
        var docInp = document.querySelector("input[name='csrfmiddlewaretoken']");
        return docInp ? docInp.value || "" : "";
    }

    function startTabLoading() {
        if (typeof window.beginTabLoading === "function") {
            window.beginTabLoading();
        } else if (typeof window.setTabLoading === "function") {
            window.setTabLoading(true);
        }
    }

    function stopTabLoading() {
        if (typeof window.endTabLoading === "function") {
            window.endTabLoading();
        } else if (typeof window.setTabLoading === "function") {
            window.setTabLoading(false);
        }
    }

    function resolveAnswerTrigger(form, extra, triggerBtn) {
        if (triggerBtn) {
            return triggerBtn;
        }
        if (!form || !form.querySelector) {
            return null;
        }
        var pickVal = extra && extra.pick ? String(extra.pick) : "";
        if (pickVal === "skip") {
            return form.querySelector("[data-testid='mg-skip']");
        }
        if (pickVal === "not_visible") {
            return form.querySelector("[data-testid='mg-not-visible'], [data-testid='mg-cant-tell']");
        }
        return form.querySelector("[data-testid='mg-answer']");
    }

    function setButtonBusy(btn, on) {
        if (!btn || btn.isConnected === false) {
            return;
        }
        var existing = btn.querySelector ? btn.querySelector("[data-mg-spinner]") : null;
        if (on) {
            if (btn._mgBusyCount === undefined || btn._mgBusyCount === 0) {
                btn._mgWasDisabled = Boolean(btn.disabled);
            }
            btn._mgBusyCount = (btn._mgBusyCount || 0) + 1;
            btn.setAttribute("aria-busy", "true");
            btn.disabled = true;
            if (!existing && typeof document.createElement === "function") {
                var sp = document.createElement("span");
                var isCompact = Boolean(
                    btn.getAttribute && (
                        btn.getAttribute("data-pick") === "skip"
                        || btn.getAttribute("data-testid") === "mg-skip"
                    )
                );
                sp.className = "loading-spinner " + (isCompact ? "loading-spinner-xs" : "loading-spinner-sm") + " loading-spinner-current";
                sp.setAttribute("data-mg-spinner", "1");
                sp.setAttribute("aria-hidden", "true");
                if (typeof btn.insertBefore === "function") {
                    btn.insertBefore(sp, btn.firstChild);
                } else if (typeof btn.appendChild === "function") {
                    btn.appendChild(sp);
                }
            }
        } else {
            if (btn._mgBusyCount && btn._mgBusyCount > 1) {
                btn._mgBusyCount -= 1;
                return;
            }
            btn._mgBusyCount = 0;
            btn.removeAttribute("aria-busy");
            if (btn._mgWasDisabled !== undefined) {
                btn.disabled = Boolean(btn._mgWasDisabled);
                delete btn._mgWasDisabled;
            }
            if (existing && existing.parentNode) {
                existing.parentNode.removeChild(existing);
            } else if (existing && typeof existing.remove === "function") {
                existing.remove();
            }
        }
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
                    var wrap = img.closest ? img.closest("[data-mg='photo-wrap'], .mg-match-frame") : null;
                    if (wrap) {
                        positionServerPins(wrap);
                        if (typeof requestAnimationFrame === "function") {
                            requestAnimationFrame(function () {
                                if (wrap.isConnected) {
                                    positionServerPins(wrap);
                                }
                            });
                        }
                    }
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
        if (window.MorphPinOverlay && typeof window.MorphPinOverlay.positionOverlayPins === "function") {
            window.MorphPinOverlay.positionOverlayPins(container);
            return;
        }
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

    function getReviewMaxPicks(form) {
        var hiddenPick = form ? form.querySelector("input[data-mg='review-pick']") : null;
        var raw = hiddenPick ? parseInt(hiddenPick.getAttribute("data-max-picks") || "1", 10) : 1;
        return isFinite(raw) && raw > 1 ? raw : 1;
    }

    function readReviewSlots(form) {
        var hiddenPick = form ? form.querySelector("input[data-mg='review-pick']") : null;
        if (!hiddenPick || !hiddenPick.value) {
            return [];
        }
        var raw = String(hiddenPick.value).trim();
        if (raw.indexOf("pin_slot:") === 0) {
            raw = raw.slice(9);
        }
        var seen = {};
        var out = [];
        raw.split(",").forEach(function (part) {
            var tok = part.trim();
            if (/^\d+$/.test(tok) && !seen[tok]) {
                seen[tok] = true;
                out.push(tok);
            }
        });
        return out;
    }

    function selectReviewPin(form, slot) {
        if (!form || slot === null || slot === undefined || slot === "") {
            return false;
        }
        var targetSlot = String(slot);
        var allEls = form.querySelectorAll("[data-mg='review-pin'], [data-mg='review-choice']");
        var exists = false;
        allEls.forEach(function (el) {
            if (String(el.getAttribute("data-slot")) === targetSlot) {
                exists = true;
            }
        });
        if (!exists) {
            return false;
        }
        var maxPicks = getReviewMaxPicks(form);
        var chosen = readReviewSlots(form);
        var pos = chosen.indexOf(targetSlot);
        if (maxPicks <= 1) {
            chosen = [targetSlot];
        } else if (pos !== -1) {
            chosen.splice(pos, 1);
        } else if (chosen.length < maxPicks) {
            chosen.push(targetSlot);
            chosen.sort(function (a, b) { return parseInt(a, 10) - parseInt(b, 10); });
        } else {
            return false;
        }
        var atMax = maxPicks > 1 && chosen.length >= maxPicks;
        allEls.forEach(function (el) {
            var s = String(el.getAttribute("data-slot"));
            var isOn = chosen.indexOf(s) !== -1;
            var isDisabled = atMax && !isOn;
            el.classList.toggle("is-selected", isOn);
            el.classList.toggle("is-disabled", isDisabled);
            el.setAttribute("aria-pressed", isOn ? "true" : "false");
            if (isDisabled) {
                el.setAttribute("aria-disabled", "true");
            } else {
                el.removeAttribute("aria-disabled");
            }
        });
        var hiddenPick = form.querySelector("input[data-mg='review-pick']");
        if (hiddenPick) {
            hiddenPick.value = chosen.length ? ("pin_slot:" + chosen.join(",")) : "";
        }
        updateAnswerButton(form);
        return true;
    }

    function updateAnswerButton(form) {
        if (!form) {
            return;
        }
        var submitBtn = form.querySelector("[data-testid='mg-answer']");
        if (!submitBtn) {
            return;
        }
        var ready = false;
        if (form.getAttribute("data-format") === "match_beetle") {
            var checkedTiles = form.querySelectorAll("input[name='pick_slots']:checked").length;
            var noneMatch = form.querySelector("[data-mg='none-match']");
            ready = checkedTiles > 0 || Boolean(noneMatch && noneMatch.checked);
        } else {
            var reviewPick = form.querySelector("input[data-mg='review-pick']");
            if (reviewPick) {
                ready = Boolean(reviewPick.value);
            } else {
                var wrap = form.querySelector("[data-mg='photo-wrap']");
                var needsPin = wrap && wrap.getAttribute("data-needs-pin") === "1";
                var pinX = form.querySelector("[data-mg='pin-x']");
                var pinY = form.querySelector("[data-mg='pin-y']");
                var hasPin = !needsPin || Boolean(pinX && pinX.value !== "" && pinY && pinY.value !== "");
                var radios = form.querySelectorAll("input[type='radio'][name='pick']");
                var hasPick = radios.length === 0 ? true : Boolean(form.querySelector("input[type='radio'][name='pick']:checked"));
                ready = hasPick && hasPin;
            }
        }
        submitBtn.disabled = !ready;
    }

    // Smooth pan & zoom matching game_play.html's makeZoomable (wheel 1x-5x, two-finger pinch, drag pan, resize clamp)
    function makeZoomable(viewport, canvas, opts) {
        opts = opts || {};
        var resetBtn = opts.resetBtn || null;
        var onTap = typeof opts.onTap === "function" ? opts.onTap : null;
        var onZoom = typeof opts.onZoom === "function" ? opts.onZoom : null;
        var clickToToggle = Boolean(opts.clickToToggle);

        var z = 1;
        var lastNotifiedZoom = 1;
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
        var lastPointerType = "";
        var parentWrap = viewport.closest ? viewport.closest("[data-mg='photo-wrap']") : null;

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
            if (parentWrap && parentWrap.classList) {
                parentWrap.classList.toggle("is-zoomed", z > 1);
            }
            if (resetBtn) {
                resetBtn.hidden = !(z > 1);
            }
            if (onZoom && (Math.abs(z - lastNotifiedZoom) >= 0.04 || (z === 1 && lastNotifiedZoom !== 1))) {
                lastNotifiedZoom = z;
                onZoom(z);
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
            if (onZoom) {
                lastNotifiedZoom = z;
                onZoom(z);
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
            var isReviewPin = Boolean(e.target && e.target.closest && e.target.closest(".mg-review-pin"));
            if (!isReviewPin && e.target && e.target.closest && e.target.closest("button, a[href]")) {
                return;
            }
            if (!pointers.size) {
                measure();
                moved = false;
                down = [e.clientX, e.clientY];
                lastPointerType = e.pointerType || "";
            }
            pointers.set(e.pointerId, [e.clientX, e.clientY]);
            if (pointers.size >= 2) {
                viewport.classList.add("is-pinching");
            }
            if (pointers.size >= 2 || (z > 1 && !isReviewPin)) {
                pointers.forEach(function (_pt, pid) {
                    try {
                        viewport.setPointerCapture(pid);
                    } catch (err) {
                        // Pointer already released
                    }
                });
            }
            if (pointers.size === 2) {
                startPinch();
                moved = true;
            } else if (pointers.size === 1 && z > 1 && !isReviewPin) {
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
            var slop = e.pointerType === "touch" ? 10 : DRAG_SLOP;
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
                if (!moved && Math.hypot(e.clientX - drag.sx, e.clientY - drag.sy) > slop) {
                    moved = true;
                    viewport.classList.add("dragging");
                }
                if (moved) {
                    tx = e.clientX - drag.x;
                    ty = e.clientY - drag.y;
                    update(false);
                }
            } else if (down && !moved && Math.hypot(e.clientX - down[0], e.clientY - down[1]) > slop) {
                moved = true;
            }
        });

        function onUp(e) {
            if (!pointers.delete(e.pointerId)) {
                return;
            }
            if (pointers.size < 2) {
                viewport.classList.remove("is-pinching");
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
            if (e.target && e.target.closest && e.target.closest("button, a[href]")) {
                return;
            }
            e.preventDefault();
            if (moved) {
                return;
            }
            if (onTap) {
                onTap(e, lastPointerType);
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
            scale: function () { return z; },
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
                viewport.classList.remove("dragging", "is-pinching");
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

    function handlePinTap(wrap, event, pointerType) {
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
        var pType = pointerType || (event && event.pointerType) || "";
        var togglePx = pType === "touch" ? 12 : PIN_TOGGLE_PX;

        // Tapping on or near the existing placed pin toggles/removes it
        if (!pinEl.hidden && pinXInput && pinXInput.value !== "" && pinYInput && pinYInput.value !== "") {
            var pinRect = pinEl.getBoundingClientRect();
            var pinCenterX = pinRect.left + pinRect.width / 2;
            var pinCenterY = pinRect.top + pinRect.height / 2;
            if (Math.hypot(event.clientX - pinCenterX, event.clientY - pinCenterY) <= togglePx) {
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
            var isResultWrap = !needsPin && Boolean(wrap.closest && wrap.closest("[data-testid='mg-result']"));
            var hasCommunityLayer = Boolean(wrap.querySelector("[data-mg-layer='community-pins']"));
            makeZoomable(viewport, canvas, {
                resetBtn: resetBtn,
                onTap: needsPin
                    ? function (ev, pointerType) { handlePinTap(wrap, ev, pointerType); }
                    : (isResultWrap
                        ? function (ev) {
                            if (ev && ev.target && ev.target.closest && ev.target.closest("button, a[href]")) {
                                return;
                            }
                            if (viewport._mgZoom && viewport._mgZoom.zoomed()) {
                                return;
                            }
                            var zoomBtn = wrap.querySelector("[data-mg='zoom-open']");
                            if (zoomBtn) {
                                zoomBtn.click();
                            }
                        }
                        : null),
                onZoom: hasCommunityLayer
                    ? function (scale) {
                        if (window.MorphPinOverlay && typeof window.MorphPinOverlay.renderCommunityPins === "function") {
                            window.MorphPinOverlay.renderCommunityPins(wrap, scale);
                        }
                    }
                    : null,
            });
        });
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

    function readCardTermsFrom(container) {
        if (!container) {
            return [];
        }
        var scriptEl = container.querySelector("#mg-card-terms") || container.querySelector("[data-mg-terms-json] script");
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

    function readExtraPhotosBySlot(scopeEl) {
        if (!scopeEl || typeof scopeEl.querySelector !== "function") {
            return {};
        }
        var holder = scopeEl.querySelector("[data-mg-extra-photos-json]");
        var scriptEl = holder ? (holder.querySelector("script") || holder) : scopeEl.querySelector("#mg-card-extra-photos");
        if (!scriptEl || !scriptEl.textContent) {
            return {};
        }
        try {
            var parsed = JSON.parse(scriptEl.textContent);
            return (parsed && typeof parsed === "object" && !Array.isArray(parsed)) ? parsed : {};
        } catch (err) {
            return {};
        }
    }

    function buildLightboxGallery(primarySrc, slot, scopeEl) {
        var safePrimary = safeSameOriginUrl(primarySrc);
        if (!safePrimary) {
            return [];
        }
        var out = [{ photo: 0, src: safePrimary }];
        var bySlot = readExtraPhotosBySlot(scopeEl);
        var key = slot !== undefined && slot !== null && slot !== "" ? String(slot) : "0";
        var extras = Array.isArray(bySlot[key]) ? bySlot[key] : [];
        for (var i = 0; i < extras.length; i += 1) {
            var ep = extras[i];
            if (!ep) {
                continue;
            }
            var pNum = parseInt(ep.photo, 10);
            var url = safeSameOriginUrl(ep.large || ep.small || "");
            if (pNum > 0 && url) {
                out.push({ photo: pNum, src: url });
            }
        }
        return out;
    }

    function formatGalleryCounter(index, total) {
        if (total <= 1) {
            return "";
        }
        if (index === 0) {
            return "Photo in question (1 / " + total + ")";
        }
        return "Other view of same specimen (" + (index + 1) + " / " + total + ")";
    }

    function activeTileOrCardButtonFrom(container, selector) {
        if (!container) {
            return null;
        }
        var activeEl = document.activeElement;
        var activeTile = activeEl && activeEl.closest ? activeEl.closest(".mg-match-tile") : null;
        if (activeTile && container.contains(activeTile)) {
            var activeBtn = activeTile.querySelector(selector);
            if (activeBtn) {
                return activeBtn;
            }
        }
        var checked = container.querySelector(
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
        return container.querySelector(selector);
    }

    function stepRadioChoice(answerForm, dir) {
        if (answerForm.getAttribute("data-format") === "match_beetle") {
            var boxes = Array.prototype.slice.call(answerForm.querySelectorAll("input[name='pick_slots']:not(:disabled)"));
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
        var reviewChoices = Array.prototype.slice.call(answerForm.querySelectorAll("[data-mg='review-choice']"));
        if (reviewChoices.length) {
            var multiReview = getReviewMaxPicks(answerForm) > 1;
            var curRev = multiReview ? reviewChoices.indexOf(document.activeElement) : -1;
            if (curRev === -1) {
                for (var rIdx = 0; rIdx < reviewChoices.length; rIdx += 1) {
                    if (reviewChoices[rIdx].classList.contains("is-selected")) {
                        curRev = rIdx;
                        break;
                    }
                }
            }
            var revStep = dir === "left" ? -1 : dir === "right" ? 1 : dir === "up" ? -2 : 2;
            var nextRev = curRev === -1 ? 0 : (curRev + revStep + reviewChoices.length) % reviewChoices.length;
            if (multiReview) {
                reviewChoices[nextRev].focus();
                return true;
            }
            var nextSlot = reviewChoices[nextRev].getAttribute("data-slot");
            if (nextSlot !== null) {
                selectReviewPin(answerForm, nextSlot);
                reviewChoices[nextRev].focus();
                return true;
            }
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

    var flaggedRowIds = {};
    var flaggedPhotoSlots = {};
    var flaggedExtraPhotos = {};

    function resolveTriggerRowId(trigger, scopeEl) {
        var rid = trigger && trigger.getAttribute ? String(trigger.getAttribute("data-row-id") || "") : "";
        if (!rid && scopeEl && scopeEl.getAttribute) {
            rid = String(scopeEl.getAttribute("data-mg-row-id") || "");
        }
        if (!rid && scopeEl && typeof scopeEl.querySelector === "function") {
            var idIn = scopeEl.querySelector("input[name='id']");
            if (idIn && idIn.value) {
                rid = String(idIn.value);
            }
        }
        return rid;
    }

    function recordFlaggedExtraPhoto(trigger, slot, photoIdx, scopeEl) {
        var rid = resolveTriggerRowId(trigger, scopeEl);
        var slotKey = slot !== undefined && slot !== null && String(slot) !== "" ? String(slot) : "0";
        if (rid && photoIdx > 0) {
            flaggedExtraPhotos[rid + ":" + slotKey + ":" + String(photoIdx)] = true;
        }
    }

    function isExtraPhotoFlagged(trigger, slot, photoIdx, scopeEl) {
        var rid = resolveTriggerRowId(trigger, scopeEl);
        var slotKey = slot !== undefined && slot !== null && String(slot) !== "" ? String(slot) : "0";
        if (!rid || !(photoIdx > 0)) {
            return false;
        }
        return Boolean(flaggedExtraPhotos[rid + ":" + slotKey + ":" + String(photoIdx)]);
    }

    function markFactButtonFlagged(btn) {
        if (!btn) {
            return;
        }
        btn.disabled = true;
        btn.setAttribute("data-flag-done", "1");
        btn.classList.add("ffm-flagged-btn");
        var lbl = btn.querySelector ? btn.querySelector("[data-flag-fact-label]") : null;
        if (lbl) {
            lbl.textContent = "Flagged for review";
        } else {
            btn.textContent = "Flagged for review";
        }
        btn.setAttribute("aria-label", "Flagged for review");
    }

    function focusLightSlider(panel) {
        if (!panel || panel.hidden || typeof panel.querySelector !== "function") {
            return;
        }
        var slider = panel.querySelector("[data-mg='brightness']");
        if (slider && typeof slider.focus === "function") {
            slider.focus();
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

    function renderInlineError(box, text, retryFn) {
        if (!box) {
            return;
        }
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
    }

    function bindLightboxSwipe(lightboxEl, getZoom, onClose, onStep) {
        if (!lightboxEl || lightboxEl._mgSwipeBound) {
            return;
        }
        lightboxEl._mgSwipeBound = true;
        var SWIPE_MIN = 60;
        var SWIPE_DOWN_MIN = 80;
        var SWIPE_QUICK = 30;
        var SWIPE_SPEED = 0.5;
        var SWIPE_EDGE = 16;
        var start = null;
        var fingers = new Set();

        function canSwipe() {
            if (!lightboxEl.open) {
                return false;
            }
            var zoomApi = typeof getZoom === "function" ? getZoom() : null;
            return !(zoomApi && typeof zoomApi.zoomed === "function" && zoomApi.zoomed());
        }

        lightboxEl.addEventListener("pointerdown", function (e) {
            if (e.pointerType !== "touch") {
                return;
            }
            fingers.add(e.pointerId);
            if (fingers.size > 1) {
                start = null;
                return;
            }
            var edge = e.clientX < SWIPE_EDGE || e.clientX > (window.innerWidth || 0) - SWIPE_EDGE;
            var busyHere = Boolean(
                e.target && e.target.closest
                && e.target.closest("input, select, [data-mg='light-panel'], #flag-roi-dialog")
            );
            start = (edge || busyHere || !canSwipe())
                ? null
                : { id: e.pointerId, x: e.clientX, y: e.clientY, t: e.timeStamp || Date.now() };
        }, true);

        function onEnd(e) {
            if (!fingers.delete(e.pointerId) || !start || start.id !== e.pointerId) {
                return;
            }
            var s = start;
            start = null;
            if (e.type !== "pointerup" || !canSwipe()) {
                return;
            }
            var dx = e.clientX - s.x;
            var dy = e.clientY - s.y;
            var dt = Math.max(1, (e.timeStamp || Date.now()) - s.t);
            var quick = function (d) { return d >= SWIPE_QUICK && (d / dt) >= SWIPE_SPEED; };
            var handled = false;
            if (dy > 1.5 * Math.abs(dx) && (dy >= SWIPE_DOWN_MIN || quick(dy))) {
                onClose();
                handled = true;
            } else if (Math.abs(dx) > 1.5 * Math.abs(dy) && (Math.abs(dx) >= SWIPE_MIN || quick(Math.abs(dx)))) {
                if (typeof onStep === "function" && onStep(dx < 0 ? 1 : -1) !== false) {
                    handled = true;
                }
            }
            if (!handled) {
                return;
            }
            var eat = function (c) { c.stopPropagation(); c.preventDefault(); };
            document.addEventListener("click", eat, true);
            setTimeout(function () { document.removeEventListener("click", eat, true); }, 400);
        }

        ["pointerup", "pointercancel"].forEach(function (evName) {
            lightboxEl.addEventListener(evName, onEnd, true);
        });
    }

    function markPickerTileFlagged(tile) {
        if (!tile || !tile.classList) {
            return;
        }
        tile.classList.add("is-flagged-tile");
        var cb = tile.querySelector ? tile.querySelector("input[name='pick_slots']") : null;
        if (cb) {
            cb.checked = false;
            cb.disabled = true;
        }
        var frame = (tile.querySelector && tile.querySelector(".mg-match-frame")) || tile;
        if (frame && (!frame.querySelector || !frame.querySelector(".mg-flag-badge")) && typeof document.createElement === "function") {
            var badge = document.createElement("span");
            badge.className = "mg-flag-badge";
            badge.setAttribute("data-testid", "mg-flag-badge");
            var ico = document.createElement("i");
            ico.className = "fi fi-rr-flag";
            ico.setAttribute("aria-hidden", "true");
            var txt = document.createElement("span");
            txt.textContent = "Flagged";
            badge.appendChild(ico);
            badge.appendChild(txt);
            frame.appendChild(badge);
        }
        var form = tile.closest ? tile.closest("form[data-mg='answer']") : null;
        if (form) {
            updateAnswerButton(form);
        }
    }

    function markPhotoButtonFlagged(btn) {
        if (!btn) {
            return;
        }
        btn.disabled = true;
        btn.classList.add("is-flagged");
        btn.setAttribute("title", "Photo flagged");
        btn.setAttribute("aria-label", "Photo flagged");
        var label = btn.querySelector ? btn.querySelector("span:not(.sr-only)") : null;
        if (label) {
            label.textContent = "Flagged";
        }
        var qTile = btn.closest ? btn.closest(".mg-match-tile") : null;
        if (qTile) {
            markPickerTileFlagged(qTile);
        }
    }

    var LB_RANKS = ["subfamily", "tribe", "genus", "species"];
    var LB_SOURCE_LABELS = {
        truth: "Validated ID",
        ai: "AI ID",
        players: "Player ID",
        expert: "Player ID, backed by an expert",
    };

    function renderDarkLightboxTaxonomy(taxEl, dialogEl, tax) {
        if (!taxEl) {
            return;
        }
        taxEl.textContent = "";
        if (!tax || !tax.has_any || !Array.isArray(tax.ranks)) {
            taxEl.hidden = true;
            if (dialogEl && dialogEl.classList) dialogEl.classList.remove("with-names");
            return;
        }
        var byRank = {};
        tax.ranks.forEach(function (rk) {
            if (rk && rk.rank) {
                byRank[String(rk.rank)] = rk;
            }
        });
        var hasAnyName = LB_RANKS.some(function (rk) {
            return Boolean(byRank[rk] && String(byRank[rk].name || "").trim());
        });
        if (!hasAnyName) {
            taxEl.hidden = true;
            if (dialogEl && dialogEl.classList) dialogEl.classList.remove("with-names");
            return;
        }
        var box = document.createElement("div");
        box.className = "lb-names";
        box.setAttribute("data-testid", "photo-names");
        var spFallback = safeSameOriginUrl(tax.species_url || "");
        LB_RANKS.forEach(function (rkKey) {
            var rk = byRank[rkKey] || {};
            var name = String(rk.name || "").trim();
            var row = document.createElement("span");
            row.setAttribute("data-tax-rank", rkKey);

            var lead = document.createElement("span");
            lead.className = "lead";
            var dots = name ? (tax.validated ? ["truth"] : (Array.isArray(rk.dots) ? rk.dots : [])) : [];
            dots.forEach(function (d) {
                var safeD = ["truth", "ai", "players", "expert"].indexOf(d) !== -1 ? d : "players";
                var dot = document.createElement("span");
                dot.className = "gtax-dot gtax-dot--" + safeD;
                dot.setAttribute("role", "img");
                var lbl = LB_SOURCE_LABELS[safeD] || "Player ID";
                dot.setAttribute("aria-label", lbl);
                dot.title = lbl;
                lead.appendChild(dot);
            });
            row.appendChild(lead);

            var rkEl = document.createElement("span");
            rkEl.className = "rk";
            rkEl.textContent = rkKey;
            row.appendChild(rkEl);

            var nmEl = document.createElement("span");
            if (name) {
                nmEl.className = "nm";
                var isItalic = Boolean(rk.italic || rkKey === "genus" || rkKey === "species");
                var labelNode = document.createElement(isItalic ? "em" : "span");
                labelNode.textContent = name;
                var href = safeSameOriginUrl(rk.url || (rkKey === "species" ? spFallback : ""));
                if (href) {
                    var a = document.createElement("a");
                    a.className = "rv-taxon-link";
                    a.href = href;
                    a.target = "_blank";
                    a.rel = "noopener";
                    a.appendChild(labelNode);
                    a.addEventListener("click", function (ev) { ev.stopPropagation(); });
                    nmEl.appendChild(a);
                } else {
                    nmEl.appendChild(labelNode);
                }
            } else {
                nmEl.className = "nm none";
                nmEl.textContent = "Unknown";
            }
            row.appendChild(nmEl);

            if (name) {
                var srcKind = tax.validated ? "truth" : String(rk.source || tax.source || "");
                var idLabel = tax.validated ? "Validated ID" : (LB_SOURCE_LABELS[srcKind] || tax.source_label || "");
                if (idLabel) {
                    var idl = document.createElement("span");
                    var safeSrc = ["ai", "players", "expert"].indexOf(srcKind) !== -1 ? srcKind : "";
                    idl.className = "idl" + (safeSrc ? " idl--" + safeSrc : "");
                    idl.textContent = idLabel + (!tax.validated && rk.sure !== null && rk.sure !== undefined ? " \u00b7 " + rk.sure + "%" : "");
                    row.appendChild(idl);
                }
            }
            box.appendChild(row);
        });
        taxEl.appendChild(box);
        taxEl.hidden = false;
        if (dialogEl && dialogEl.classList) dialogEl.classList.add("with-names");
    }

    function applyFlaggedStateIn(container) {
        if (!container || !container.querySelectorAll) {
            return;
        }
        container.querySelectorAll("[data-flag-fact-open]").forEach(function (btn) {
            var rid = String(btn.getAttribute("data-flag-row-id") || "");
            if (rid && flaggedRowIds[rid]) {
                markFactButtonFlagged(btn);
            }
        });
        container.querySelectorAll("[data-mg-report-open]").forEach(function (btn) {
            var rid = String(btn.getAttribute("data-row-id") || "");
            var slot = String(btn.getAttribute("data-slot") || "0");
            if (rid && flaggedPhotoSlots[rid + ":" + slot]) {
                markPhotoButtonFlagged(btn);
            }
        });
    }

    function recordFlaggedPhotoSlot(trigger, slot, scopeEl) {
        var rid = trigger && trigger.getAttribute ? String(trigger.getAttribute("data-row-id") || "") : "";
        if (!rid && scopeEl && scopeEl.getAttribute) {
            rid = String(scopeEl.getAttribute("data-mg-row-id") || "");
        }
        if (rid) {
            flaggedPhotoSlots[rid + ":" + String(slot !== undefined && slot !== null ? slot : "0")] = true;
        }
    }

    if (typeof document.addEventListener === "function") {
        document.addEventListener("flagfact:submitted", function (event) {
            var detail = event && event.detail ? event.detail : null;
            if (!detail || !detail.rowId) {
                return;
            }
            flaggedRowIds[String(detail.rowId)] = true;
            applyFlaggedStateIn(document.getElementById("mg-previous-body"));
            applyFlaggedStateIn(document.getElementById("mg-card"));
            applyFlaggedStateIn(document.getElementById("mixed-extra-inner"));
        });
    }

    function isPreviousViewOpen(el) {
        var target = el || document.getElementById("mg-previous-dialog");
        if (!target) {
            return false;
        }
        if (typeof target.showModal === "function") {
            return Boolean(target.open);
        }
        return !target.hidden;
    }

    var syncActivePhotoFilter = null;

    function openPreviousDialogWith(html) {
        var prevDlg = document.getElementById("mg-previous-dialog");
        var prevBody = document.getElementById("mg-previous-body");
        if (!prevDlg || !prevBody || !html) {
            return false;
        }
        if (window.GameProgressPopover && typeof window.GameProgressPopover.close === "function") {
            if (typeof window.GameProgressPopover.isOpen !== "function" || window.GameProgressPopover.isOpen()) {
                window.GameProgressPopover.close();
            }
        }
        prevBody.innerHTML = html;
        var prevExtra = prevBody.querySelector("#mg-card-extra-photos");
        if (prevExtra) {
            prevExtra.id = "mg-prev-extra-photos";
        }
        var prevTax = prevBody.querySelector("#mg-card-taxonomy");
        if (prevTax) {
            prevTax.id = "mg-prev-taxonomy";
        }
        prevBody.querySelectorAll("form[data-mg='next'], [data-mg='next'], [data-mg='flag']").forEach(function (el) {
            el.remove();
        });
        var prevFoot = prevDlg.querySelector ? prevDlg.querySelector("[data-mg-previous-foot]") : null;
        var sideFooter = prevBody.querySelector(".mg-side-footer");
        if (sideFooter && typeof document.createElement === "function") {
            while (sideFooter.firstChild) {
                sideFooter.removeChild(sideFooter.firstChild);
            }
            var retBtn = document.createElement("button");
            retBtn.type = "button";
            retBtn.className = "btn-primary mg-tap mg-previous-return";
            retBtn.setAttribute("data-mg-previous-close", "1");
            retBtn.setAttribute("data-testid", "mg-previous-return");
            retBtn.textContent = "Back to game";
            sideFooter.appendChild(retBtn);
            if (prevFoot) prevFoot.hidden = true;
        } else if (prevFoot) {
            prevFoot.hidden = false;
        }
        var prevSide = prevBody.querySelector(".mg-area-side");
        if (prevSide && prevSide.children && prevSide.children.length === 0) {
            prevSide.hidden = true;
        }
        applyFlaggedStateIn(prevBody);
        if (typeof syncActivePhotoFilter === "function") {
            syncActivePhotoFilter();
        }
        // Reveal view BEFORE pin/zoom measurement so community pin clustering sees real dimensions instead of 0x0
        if (typeof prevDlg.showModal === "function") {
            if (!prevDlg.open) {
                prevDlg.showModal();
            }
        } else {
            prevDlg.hidden = false;
            prevDlg.open = true;
            prevDlg.setAttribute("data-open", "1");
        }
        if (prevBody.scrollTop > 0) {
            prevBody.scrollTop = 0;
        }
        upgradeProgressivePhotos(prevBody);
        positionServerPins(prevBody);
        initCardZoomables(prevBody);
        if (typeof requestAnimationFrame === "function") {
            requestAnimationFrame(function () {
                if (isPreviousViewOpen(prevDlg) && prevBody.isConnected) {
                    positionServerPins(prevBody);
                }
            });
        }
        prevBody.querySelectorAll("[data-mg='photo-img']").forEach(function (img) {
            img.addEventListener("load", function () {
                var inBody = prevBody.contains ? prevBody.contains(img) : img.isConnected;
                if (isPreviousViewOpen(prevDlg) && inBody) {
                    positionServerPins(prevBody);
                }
            }, { once: true });
        });
        var focusTarget = prevBody.querySelector("[data-mg-previous-close]") || document.getElementById("mg-previous-done");
        if (focusTarget && typeof focusTarget.focus === "function") {
            focusTarget.focus();
        }
        return true;
    }

    function closePreviousDialog() {
        var prevDlg = document.getElementById("mg-previous-dialog");
        if (!prevDlg) {
            return false;
        }
        var wasOpen = isPreviousViewOpen(prevDlg);
        if (typeof prevDlg.close === "function" && prevDlg.open) {
            prevDlg.close();
        } else {
            prevDlg.hidden = true;
            prevDlg.open = false;
            prevDlg.removeAttribute("data-open");
            prevDlg.removeAttribute("open");
        }
        return wasOpen;
    }

    // Embedded Morphology card host for Mixed / All modes inside game_play.html (100% parity with solo Morphology)
    function createEmbeddedHost(opts) {
        opts = opts || {};
        var hostEl = opts.hostEl;
        var cardEl = opts.cardEl || hostEl;
        if (!hostEl || !cardEl) {
            return null;
        }

        var lightbox = document.getElementById("mg-lightbox");
        var lightboxViewport = document.getElementById("mg-lightbox-viewport");
        var lightboxCanvas = document.getElementById("mg-lightbox-canvas");
        var lightboxImg = document.getElementById("mg-lightbox-img");
        var lightboxOverlay = document.getElementById("mg-lightbox-overlay");
        var lightboxTitle = document.getElementById("mg-lightbox-title");
        var lightboxCount = document.getElementById("mg-lightbox-count");
        var lightboxPrev = document.getElementById("mg-lightbox-prev");
        var lightboxNext = document.getElementById("mg-lightbox-next");
        var lightboxReset = document.getElementById("mg-lightbox-reset");
        var lightboxFlagBtn = document.getElementById("mg-lightbox-flag");
        var lightboxLightPanel = document.getElementById("mg-lightbox-light-panel");
        var lightboxLightToggle = document.getElementById("mg-lightbox-light-toggle");
        var termDialog = document.getElementById("mg-term-dialog");
        var termList = document.getElementById("mg-term-list");
        var prevDialog = document.getElementById("mg-previous-dialog");

        var lightboxZoom = null;
        var brightness = 100;
        var contrast = 100;
        var shownAt = Date.now();
        var readyAt = Date.now() + MASH_GUARD_MS;
        var busy = false;
        var activeLightboxSlot = null;
        var activeLightboxSourceWrap = null;
        var activeLightboxScope = null;
        var activeLightboxGallery = [];
        var activeLightboxIndex = 0;
        var lastResultHtml = "";
        var history = [];
        var MAX_HISTORY = 2;

        function applyFilter() {
            syncActivePhotoFilter = applyFilter;
            var val = (brightness === 100 && contrast === 100)
                ? ""
                : ("brightness(" + brightness + "%) contrast(" + contrast + "%)");
            var activePrev = prevDialog || document.getElementById("mg-previous-dialog");
            [hostEl, lightbox, activePrev].forEach(function (target) {
                if (!target) return;
                if (val) target.style.setProperty("--mg-photo-filter", val);
                else target.style.removeProperty("--mg-photo-filter");
            });
            [hostEl, lightbox, activePrev].forEach(function (scope) {
                if (!scope) return;
                scope.querySelectorAll("[data-mg='light-toggle']").forEach(function (btn) {
                    btn.classList.toggle("is-on", brightness !== 100 || contrast !== 100);
                });
                scope.querySelectorAll("[data-mg='brightness']").forEach(function (el) {
                    if (String(el.value) !== String(brightness)) el.value = String(brightness);
                });
                scope.querySelectorAll("[data-mg='contrast']").forEach(function (el) {
                    if (String(el.value) !== String(contrast)) el.value = String(contrast);
                });
            });
        }
        syncActivePhotoFilter = applyFilter;

        function resetFilter() {
            brightness = 100;
            contrast = 100;
            applyFilter();
        }

        function closeLightboxLightPanel() {
            if (lightboxLightPanel && !lightboxLightPanel.hidden) {
                lightboxLightPanel.hidden = true;
                if (lightboxLightToggle) lightboxLightToggle.setAttribute("aria-expanded", "false");
                return true;
            }
            return false;
        }

        function findReportTriggerForSlot(slot, scopeEl, allowDisabled) {
            var scope = scopeEl || cardEl;
            if (!scope) return null;
            var hasSlot = slot !== null && slot !== undefined && String(slot) !== "";
            var wanted = hasSlot ? String(slot) : "";
            var sel = allowDisabled ? "[data-mg-report-open]" : "[data-mg-report-open]:not(:disabled)";
            var btns = scope.querySelectorAll(sel);
            if (hasSlot) {
                for (var i = 0; i < btns.length; i += 1) {
                    if ((btns[i].getAttribute("data-slot") || "0") === wanted) {
                        return btns[i];
                    }
                }
                return null;
            }
            for (var j = 0; j < btns.length; j += 1) {
                if ((btns[j].getAttribute("data-slot") || "0") === "0") {
                    return btns[j];
                }
            }
            return btns[0] || null;
        }

        function syncLightboxSlide() {
            var item = activeLightboxGallery[activeLightboxIndex] || activeLightboxGallery[0];
            if (!item || !lightboxImg) return;
            var total = activeLightboxGallery.length;
            var activePhoto = item.photo || 0;
            if (lightboxZoom) lightboxZoom.reset();
            lightboxImg.src = item.src;
            lightboxImg.alt = activeLightboxIndex === 0 ? "Beetle photo in question" : "Other view of same specimen";
            if (lightboxCount) {
                var counterText = formatGalleryCounter(activeLightboxIndex, total);
                lightboxCount.textContent = counterText;
                lightboxCount.hidden = !counterText;
                lightboxCount.classList.toggle("is-primary", activeLightboxIndex === 0 && total > 1);
            }
            var hasMany = total > 1;
            if (lightboxPrev) lightboxPrev.hidden = !hasMany;
            if (lightboxNext) lightboxNext.hidden = !hasMany;
            if (lightboxFlagBtn) {
                var trig = findReportTriggerForSlot(activeLightboxSlot, activeLightboxScope, activePhoto > 0);
                var canFlag = Boolean(trig) && (activePhoto === 0 || !isExtraPhotoFlagged(trig, activeLightboxSlot, activePhoto, activeLightboxScope));
                lightboxFlagBtn.hidden = !canFlag;
            }
            if (lightboxOverlay) {
                if (activeLightboxIndex === 0 && activeLightboxSourceWrap && window.MorphPinOverlay) {
                    window.MorphPinOverlay.syncLightboxOverlay(activeLightboxSourceWrap, lightboxCanvas, lightboxOverlay, 1);
                    if (typeof requestAnimationFrame === "function") {
                        requestAnimationFrame(function () {
                            if (lightbox.open && activeLightboxIndex === 0 && activeLightboxSourceWrap && lightboxOverlay && window.MorphPinOverlay) {
                                var scale = lightboxZoom && typeof lightboxZoom.scale === "function" ? lightboxZoom.scale() : 1;
                                window.MorphPinOverlay.updateLightboxCommunityPins(
                                    activeLightboxSourceWrap,
                                    lightboxCanvas,
                                    lightboxOverlay,
                                    scale
                                );
                            }
                        });
                    }
                } else {
                    if (window.MorphPinOverlay) window.MorphPinOverlay.clearLightboxOverlay(lightboxOverlay);
                    lightboxOverlay.hidden = true;
                }
            }
        }

        function stepLightbox(delta) {
            if (activeLightboxGallery.length <= 1) return;
            activeLightboxIndex = (activeLightboxIndex + delta + activeLightboxGallery.length) % activeLightboxGallery.length;
            syncLightboxSlide();
        }

        function readCardTaxonomyFrom(scopeEl, slot) {
            if (!scopeEl || typeof scopeEl.querySelector !== "function") {
                return null;
            }
            var holder = scopeEl.querySelector("[data-mg-taxonomy-json]");
            var scriptEl = holder ? (holder.querySelector("script") || holder) : null;
            if (!scriptEl || !scriptEl.textContent) {
                return null;
            }
            try {
                var parsed = JSON.parse(scriptEl.textContent);
                if (!parsed || typeof parsed !== "object") {
                    return null;
                }
                var hasSlot = slot !== undefined && slot !== null && String(slot) !== "";
                var key = hasSlot ? String(slot) : "0";
                var tax = Object.prototype.hasOwnProperty.call(parsed, key) ? parsed[key] : null;
                return tax && tax.has_any && Array.isArray(tax.ranks) ? tax : null;
            } catch (_err) {
                return null;
            }
        }

        function renderMorphLightboxTaxonomy(tax) {
            renderDarkLightboxTaxonomy(document.getElementById("mg-lb-taxonomy"), lightbox, tax);
        }

        function openLightbox(src, title, slot, sourceWrap) {
            if (!lightbox || !lightboxImg) return;
            activeLightboxSlot = (slot !== undefined && slot !== null && String(slot) !== "") ? String(slot) : "";
            activeLightboxScope = (sourceWrap && sourceWrap.closest ? sourceWrap.closest(".mg-card") : null) || cardEl;
            var gallery = buildLightboxGallery(src, activeLightboxSlot, activeLightboxScope);
            if (!gallery.length) return;
            closeLightboxLightPanel();
            activeLightboxGallery = gallery;
            activeLightboxIndex = 0;
            activeLightboxSourceWrap = (
                sourceWrap
                && !sourceWrap.classList.contains("mg-match-frame")
                && (
                    (sourceWrap.closest && sourceWrap.closest("[data-testid='mg-result']"))
                    || sourceWrap.getAttribute("data-pin-review") === "1"
                )
            ) ? sourceWrap : null;
            if (lightboxTitle) lightboxTitle.textContent = title || "Inspect specimen";
            renderMorphLightboxTaxonomy(readCardTaxonomyFrom(activeLightboxScope, activeLightboxSlot));
            if (typeof lightbox.showModal === "function") {
                if (!lightbox.open) lightbox.showModal();
            } else {
                lightbox.setAttribute("open", "");
            }
            syncLightboxSlide();
            for (var i = 1; i < activeLightboxGallery.length; i += 1) {
                if (activeLightboxGallery[i].src) {
                    loadDecoded(activeLightboxGallery[i].src).catch(function () {});
                }
            }
        }

        function closeLightbox() {
            if (!lightbox) return;
            closeLightboxLightPanel();
            renderMorphLightboxTaxonomy(null);
            activeLightboxSourceWrap = null;
            activeLightboxScope = null;
            activeLightboxGallery = [];
            activeLightboxIndex = 0;
            if (lightboxOverlay) {
                if (window.MorphPinOverlay) window.MorphPinOverlay.clearLightboxOverlay(lightboxOverlay);
                lightboxOverlay.hidden = true;
            }
            if (lightboxZoom) lightboxZoom.reset();
            if (typeof lightbox.close === "function" && lightbox.open) lightbox.close();
            else lightbox.removeAttribute("open");
        }

        function openTermDialog(scopeEl) {
            if (!termDialog || !termList) return;
            var terms = readCardTermsFrom(scopeEl || cardEl);
            if (!terms.length) return;
            termList.textContent = "";
            terms.forEach(function (entry) {
                if (!entry || !entry.term) return;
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
                if (!termDialog.open) termDialog.showModal();
            } else {
                termDialog.setAttribute("open", "");
            }
        }

        function closeTermDialog() {
            if (!termDialog) return;
            if (typeof termDialog.close === "function" && termDialog.open) termDialog.close();
            else termDialog.removeAttribute("open");
        }

        function embeddedFlagModalOpen() {
            return Boolean(window.FlagRoiModal && window.FlagRoiModal.isOpen());
        }

        function openReportDialog(trigger, extraOpts) {
            if (!trigger || !window.FlagRoiModal) return;
            var scopeEl = (trigger.closest ? trigger.closest(".mg-card") : null) || cardEl;
            var rowId = trigger.getAttribute("data-row-id") || "";
            if (!rowId && scopeEl) {
                var idInput = scopeEl.querySelector("input[name='id']");
                rowId = idInput ? idInput.value : "";
            }
            if (!rowId) return;
            var slot = trigger.getAttribute("data-slot") || "0";
            var answered = trigger.getAttribute("data-answered") === "1";
            var photoIdx = (extraOpts && extraOpts.photo) ? (parseInt(extraOpts.photo, 10) || 0) : 0;
            var actionUrl = safeSameOriginUrl(
                opts.reportImageUrl
                || (lightbox && lightbox.getAttribute("data-report-image-url"))
                || ""
            );
            if (!actionUrl) return;
            var payload = photoIdx > 0 ? { id: rowId, slot: slot, photo: photoIdx } : { id: rowId, slot: slot };
            window.FlagRoiModal.open({
                url: actionUrl,
                payload: payload,
                contentType: "form",
                includeWrongName: answered,
                onSuccess: function (body) {
                    if (photoIdx > 0) {
                        recordFlaggedExtraPhoto(trigger, slot, photoIdx, scopeEl);
                        if (typeof opts.onToast === "function") {
                            opts.onToast({
                                kind: "notice",
                                title: "Photo flagged",
                                text: "Sent to curators for review.",
                                icon: "fi-rr-flag",
                            });
                        }
                        return;
                    }
                    if (body && body.advance) {
                        if (typeof opts.onToast === "function") {
                            opts.onToast({
                                kind: "notice",
                                title: "Photo flagged",
                                text: "Sent to curators for review.",
                                icon: "fi-rr-flag",
                            });
                        }
                        if (typeof opts.onNext === "function") opts.onNext();
                    } else {
                        markTriggerFlagged(trigger, body && body.slot !== undefined ? body.slot : slot, scopeEl);
                        if (typeof opts.onToast === "function") {
                            opts.onToast({
                                kind: "notice",
                                title: "Photo flagged",
                                text: "Sent to curators for review.",
                                icon: "fi-rr-flag",
                            });
                        }
                    }
                },
            });
        }

        function markTriggerFlagged(trigger, slot, scopeEl) {
            var scope = scopeEl || (trigger && trigger.closest ? trigger.closest(".mg-card") : null) || cardEl;
            recordFlaggedPhotoSlot(trigger, slot, scope);
            var targets = [];
            if (trigger && trigger.isConnected) targets.push(trigger);
            if (scope) {
                scope.querySelectorAll("[data-mg-report-open]").forEach(function (btn) {
                    if ((btn.getAttribute("data-slot") || "0") === String(slot) && targets.indexOf(btn) === -1) {
                        targets.push(btn);
                    }
                });
            }
            targets.forEach(markPhotoButtonFlagged);
        }

        function closeOpenLightPanel() {
            var scopes = [];
            if (isPreviousViewOpen(prevDialog)) scopes.push(prevDialog);
            if (cardEl) scopes.push(cardEl);
            for (var i = 0; i < scopes.length; i += 1) {
                var panel = scopes[i].querySelector("[data-mg='light-panel']:not([hidden])");
                if (panel) {
                    panel.hidden = true;
                    var scope = panel.closest(".mg-photo-wrap, .mg-match-toolbar") || scopes[i];
                    var toggle = scope.querySelector("[data-mg='light-toggle']");
                    if (toggle) toggle.setAttribute("aria-expanded", "false");
                    return true;
                }
            }
            return false;
        }

        function getBackContext() {
            var resEl = cardEl.querySelector("[data-testid='mg-result']");
            return {
                onResult: Boolean(resEl),
                rowId: resEl ? String(resEl.getAttribute("data-mg-row-id") || "") : "",
            };
        }

        function recordLocalResult(html) {
            if (!html) return;
            var resEl = cardEl.querySelector("[data-testid='mg-result']");
            var rowId = resEl ? String(resEl.getAttribute("data-mg-row-id") || "") : "";
            var existingIdx = -1;
            if (rowId) {
                for (var i = 0; i < history.length; i += 1) {
                    if (history[i].rowId === rowId) {
                        existingIdx = i;
                        break;
                    }
                }
            }
            if (existingIdx !== -1) {
                history[existingIdx].html = html;
            } else {
                history.push({ rowId: rowId, html: html });
                if (history.length > MAX_HISTORY) history.shift();
            }
            lastResultHtml = html;
        }

        function getLocalEarlierHtml(ctx) {
            if (ctx && ctx.onResult) {
                return history.length > 1 ? history[history.length - 2].html : "";
            }
            return history.length > 0 ? history[history.length - 1].html : lastResultHtml;
        }

        function syncBackButton() {
            var backBtn = cardEl.querySelector("[data-testid='mg-back']");
            if (!backBtn) return;
            var ctx = getBackContext();
            var hasBack = typeof opts.canBack === "function"
                ? Boolean(opts.canBack(ctx))
                : Boolean(getLocalEarlierHtml(ctx));
            backBtn.setAttribute("aria-disabled", hasBack ? "false" : "true");
            if (backBtn.classList && backBtn.classList.contains("mg-empty-back")) {
                backBtn.hidden = !hasBack;
            }
        }

        function triggerBack() {
            var ctx = getBackContext();
            if (typeof opts.onBack === "function") {
                return Boolean(opts.onBack(ctx));
            }
            var html = getLocalEarlierHtml(ctx);
            if (!html) return false;
            var opened = openPreviousDialogWith(html);
            if (opened) applyFilter();
            return opened;
        }

        function mountHtml(html, mountOpts) {
            mountOpts = mountOpts || {};
            cardEl.innerHTML = html || "";
            if (cardEl.querySelector("[data-testid='mg-nothing-left']")) {
                syncBackButton();
                return false;
            }
            shownAt = Date.now();
            readyAt = shownAt + MASH_GUARD_MS;
            if (!mountOpts.keepFilter) {
                resetFilter();
            } else {
                applyFilter();
            }
            upgradeProgressivePhotos(cardEl);
            positionServerPins(cardEl);
            initCardZoomables(cardEl);
            applyFlaggedStateIn(cardEl);
            if (cardEl.querySelector("[data-testid='mg-result']")) {
                recordLocalResult(html || "");
            }
            syncBackButton();
            if (hostEl.scrollTop > 0) hostEl.scrollTop = 0;
            var nextBtn = cardEl.querySelector("[data-testid='mg-next']");
            if (nextBtn) nextBtn.focus();
            return true;
        }

        function triggerNext(triggerBtn) {
            if (busy) return;
            if (Date.now() < readyAt) return;
            if (typeof opts.onNext !== "function") return;
            var nextBtn = triggerBtn || cardEl.querySelector("[data-testid='mg-next']");
            busy = true;
            cardEl.setAttribute("aria-busy", "true");
            setButtonBusy(nextBtn, true);
            startTabLoading();
            Promise.resolve().then(function () {
                return opts.onNext();
            }).catch(function () {
                // Host handles transition error display
            }).then(function () {
                busy = false;
                setButtonBusy(nextBtn, false);
                cardEl.removeAttribute("aria-busy");
                stopTabLoading();
            });
        }

        function submitAnswerForm(form, extra, triggerBtn) {
            if (busy || !form) return;
            if (Date.now() < readyAt) return;
            if (form.getAttribute("data-format") === "match_beetle") {
                syncNotVisibleSlots(form);
            }
            var fd = new FormData(form);
            Object.keys(extra || {}).forEach(function (k) { fd.set(k, extra[k]); });
            fd.set("seconds", String(Math.max(0, Math.round((Date.now() - shownAt) / 1000))));
            var pickVal = String(fd.get("pick") || "");
            var submittedId = String(fd.get("id") || "");
            var actionUrl = safeSameOriginUrl(form.getAttribute("action") || opts.answerUrl || "");
            if (!actionUrl) return;
            var activeBtn = resolveAnswerTrigger(form, extra || { pick: pickVal }, triggerBtn);
            var prevErr = form.querySelector(".mg-error");
            if (prevErr) {
                prevErr.textContent = "";
                prevErr.hidden = true;
            }
            busy = true;
            cardEl.setAttribute("aria-busy", "true");
            setButtonBusy(activeBtn, true);
            startTabLoading();
            function retry() {
                submitAnswerForm(form, extra, activeBtn);
            }
            fetch(actionUrl, {
                method: "POST",
                body: fd,
                credentials: "same-origin",
                headers: { "X-CSRFToken": readCsrfToken(form), "X-Requested-With": "XMLHttpRequest" },
            }).then(function (resp) {
                return resp.json().catch(function () { return {}; }).then(function (payload) {
                    return { ok: resp.ok, status: resp.status, payload: payload };
                });
            }).then(function (res) {
                if (!res.ok) {
                    var errEl = form.querySelector(".mg-error");
                    renderInlineError(
                        errEl,
                        (res.payload && res.payload.error) || "Could not submit.",
                        res.status >= 500 ? retry : null
                    );
                    return;
                }
                var payload = res.payload || {};
                var skipped = pickVal === "skip";
                if (!skipped && payload.card) {
                    lastResultHtml = payload.card;
                }
                if (typeof opts.onAnswered === "function") {
                    opts.onAnswered(payload, { skipped: skipped, pick: pickVal, rowId: submittedId });
                }
                if (skipped) {
                    if (typeof opts.onNext === "function") {
                        return Promise.resolve(opts.onNext());
                    }
                    return;
                }
                if (payload.card) {
                    mountHtml(payload.card, { keepFilter: true });
                } else if (typeof opts.onNext === "function") {
                    return Promise.resolve(opts.onNext());
                }
            }).catch(function () {
                var errEl = form.querySelector(".mg-error");
                renderInlineError(errEl, "Could not reach the server. Please try again.", retry);
            }).then(function () {
                busy = false;
                setButtonBusy(activeBtn, false);
                cardEl.removeAttribute("aria-busy");
                stopTabLoading();
            });
        }

        // Wire shared dialogs once
        if (lightbox && !lightbox._mgBound) {
            lightbox._mgBound = true;
            var lbClose = document.getElementById("mg-lightbox-close");
            var lbCloseBtn = document.getElementById("mg-lightbox-close-btn");
            if (lightboxViewport && lightboxCanvas) {
                lightboxZoom = makeZoomable(lightboxViewport, lightboxCanvas, {
                    resetBtn: lightboxReset,
                    clickToToggle: false,
                    onZoom: function (scale) {
                        if (activeLightboxIndex === 0 && activeLightboxSourceWrap && lightboxOverlay && window.MorphPinOverlay) {
                            window.MorphPinOverlay.updateLightboxCommunityPins(
                                activeLightboxSourceWrap,
                                lightboxCanvas,
                                lightboxOverlay,
                                scale
                            );
                        } else if (lightboxOverlay && activeLightboxIndex > 0) {
                            if (window.MorphPinOverlay) window.MorphPinOverlay.clearLightboxOverlay(lightboxOverlay);
                            lightboxOverlay.hidden = true;
                        }
                    },
                });
            }
            if (lightboxImg) {
                lightboxImg.addEventListener("load", function () {
                    if (activeLightboxIndex === 0 && activeLightboxSourceWrap && lightboxOverlay && window.MorphPinOverlay) {
                        var scale = lightboxZoom && typeof lightboxZoom.scale === "function" ? lightboxZoom.scale() : 1;
                        window.MorphPinOverlay.updateLightboxCommunityPins(
                            activeLightboxSourceWrap,
                            lightboxCanvas,
                            lightboxOverlay,
                            scale
                        );
                    } else if (lightboxOverlay && activeLightboxIndex > 0) {
                        if (window.MorphPinOverlay) window.MorphPinOverlay.clearLightboxOverlay(lightboxOverlay);
                        lightboxOverlay.hidden = true;
                    }
                });
            }
            if (lightboxReset) {
                lightboxReset.addEventListener("click", function () { if (lightboxZoom) lightboxZoom.reset(); });
            }
            if (lightboxFlagBtn) {
                lightboxFlagBtn.addEventListener("click", function () {
                    var active = activeLightboxGallery[activeLightboxIndex] || activeLightboxGallery[0];
                    var photoIdx = active ? (active.photo || 0) : 0;
                    var trig = findReportTriggerForSlot(activeLightboxSlot, activeLightboxScope, photoIdx > 0);
                    closeLightbox();
                    if (trig) openReportDialog(trig, { photo: photoIdx });
                });
            }
            if (lbClose) lbClose.addEventListener("click", closeLightbox);
            if (lbCloseBtn) lbCloseBtn.addEventListener("click", closeLightbox);
            lightbox.addEventListener("click", function (ev) {
                var isBackdrop = (
                    ev.target === lightbox
                    || Boolean(ev.target && ev.target.classList && ev.target.classList.contains("mg-lightbox-body"))
                );
                if (isBackdrop) {
                    if (mgLbLightDismissedOnDown || mgLbSkipBackdropClose) {
                        mgLbLightDismissedOnDown = false;
                        mgLbSkipBackdropClose = false;
                        mgLbPointerDownOnBackdrop = null;
                        return;
                    }
                    var startedOnBackdrop = mgLbPointerDownOnBackdrop;
                    mgLbPointerDownOnBackdrop = null;
                    if (startedOnBackdrop !== false) {
                        closeLightbox();
                    }
                    return;
                }
                if (ev.target.closest && ev.target.closest("[data-mg='lb-prev']")) {
                    ev.preventDefault();
                    stepLightbox(-1);
                    return;
                }
                if (ev.target.closest && ev.target.closest("[data-mg='lb-next']")) {
                    ev.preventDefault();
                    stepLightbox(1);
                    return;
                }
                var lt = ev.target.closest ? ev.target.closest("[data-mg='light-toggle']") : null;
                if (lt && lightboxLightPanel) {
                    ev.preventDefault();
                    lightboxLightPanel.hidden = !lightboxLightPanel.hidden;
                    lt.setAttribute("aria-expanded", String(!lightboxLightPanel.hidden));
                    focusLightSlider(lightboxLightPanel);
                    return;
                }
                if (ev.target.closest && ev.target.closest("[data-mg='light-reset']")) {
                    ev.preventDefault();
                    resetFilter();
                }
            });
            bindLightboxSwipe(
                lightbox,
                function () { return lightboxZoom; },
                closeLightbox,
                function (delta) {
                    if (activeLightboxGallery.length <= 1) return false;
                    stepLightbox(delta);
                    return true;
                }
            );
            lightbox.addEventListener("input", function (ev) {
                var kind = ev.target && ev.target.getAttribute ? ev.target.getAttribute("data-mg") : "";
                if (kind === "brightness") {
                    brightness = parseInt(ev.target.value, 10) || 100;
                    applyFilter();
                } else if (kind === "contrast") {
                    contrast = parseInt(ev.target.value, 10) || 100;
                    applyFilter();
                }
            });
        }
        if (termDialog && !termDialog._mgBound) {
            termDialog._mgBound = true;
            var tClose = document.getElementById("mg-term-close");
            var tCloseBtn = document.getElementById("mg-term-close-btn");
            if (tClose) tClose.addEventListener("click", closeTermDialog);
            if (tCloseBtn) tCloseBtn.addEventListener("click", closeTermDialog);
            termDialog.addEventListener("click", function (ev) { if (ev.target === termDialog) closeTermDialog(); });
        }
        if (prevDialog && !prevDialog._mgBound) {
            prevDialog._mgBound = true;
            var pClose = document.getElementById("mg-previous-close");
            var pDone = document.getElementById("mg-previous-done");
            if (pClose) pClose.addEventListener("click", closePreviousDialog);
            if (pDone) pDone.addEventListener("click", closePreviousDialog);
            prevDialog.addEventListener("click", function (ev) {
                if (ev.target === prevDialog && typeof prevDialog.showModal === "function") {
                    closePreviousDialog();
                    return;
                }
                if (!isPreviousViewOpen(prevDialog)) return;
                var prevCloseTrigger = ev.target && ev.target.closest ? ev.target.closest("[data-mg-previous-close]") : null;
                if (prevCloseTrigger) {
                    ev.preventDefault();
                    closePreviousDialog();
                    return;
                }
                var zoomBtn = ev.target && ev.target.closest ? ev.target.closest("[data-mg='zoom-open'], [data-mg='more-photos']") : null;
                if (zoomBtn) {
                    ev.preventDefault();
                    ev.stopPropagation();
                    var sourceWrap = zoomBtn.closest ? zoomBtn.closest("[data-mg='photo-wrap'], .mg-match-frame") : null;
                    openLightbox(
                        zoomBtn.getAttribute("data-zoom-src"),
                        zoomBtn.getAttribute("data-zoom-label"),
                        zoomBtn.getAttribute("data-zoom-slot"),
                        sourceWrap
                    );
                    return;
                }
                var reportBtn = ev.target && ev.target.closest ? ev.target.closest("[data-mg-report-open]") : null;
                if (reportBtn) {
                    ev.preventDefault();
                    ev.stopPropagation();
                    if (!reportBtn.disabled) openReportDialog(reportBtn);
                    return;
                }
                var termTrigger = ev.target && ev.target.closest ? ev.target.closest("[data-mg-terms-open]") : null;
                if (termTrigger) {
                    ev.preventDefault();
                    ev.stopPropagation();
                    openTermDialog((termTrigger.closest ? termTrigger.closest(".mg-card") : null) || cardEl);
                    return;
                }
                var lightToggle = ev.target && ev.target.closest ? ev.target.closest("[data-mg='light-toggle']") : null;
                if (lightToggle) {
                    ev.preventDefault();
                    var lScope = lightToggle.closest(".mg-photo-wrap, .mg-match-toolbar") || prevDialog;
                    var lPanel = lScope.querySelector("[data-mg='light-panel']");
                    if (lPanel) {
                        lPanel.hidden = !lPanel.hidden;
                        lightToggle.setAttribute("aria-expanded", String(!lPanel.hidden));
                        focusLightSlider(lPanel);
                    }
                    return;
                }
                if (ev.target && ev.target.closest && ev.target.closest("[data-mg='light-reset']")) {
                    ev.preventDefault();
                    resetFilter();
                    return;
                }
                var resetBtn = ev.target && ev.target.closest ? ev.target.closest("[data-mg='reset-zoom']") : null;
                if (resetBtn) {
                    ev.preventDefault();
                    resetPinZoom(resetBtn.closest("[data-mg='photo-wrap'], [data-mg='lightbox-wrap']"));
                    return;
                }
                var prevTileFrame = ev.target && ev.target.closest ? ev.target.closest(".mg-match-result-tile .mg-match-frame") : null;
                if (prevTileFrame && !(ev.target.closest && ev.target.closest("button, a[href]"))) {
                    handleResultTileFrameTap(ev, prevTileFrame, openLightbox);
                }
            });
            prevDialog.addEventListener("input", function (ev) {
                if (!isPreviousViewOpen(prevDialog)) return;
                var kind = ev.target && ev.target.getAttribute ? ev.target.getAttribute("data-mg") : "";
                if (kind === "brightness") {
                    brightness = parseInt(ev.target.value, 10) || 100;
                    applyFilter();
                } else if (kind === "contrast") {
                    contrast = parseInt(ev.target.value, 10) || 100;
                    applyFilter();
                }
            });
        }

        // Host delegated listeners
        hostEl.addEventListener("click", function (ev) {
            if (!opts.isActive || !opts.isActive()) return;
            var zoomBtn = ev.target.closest ? ev.target.closest("[data-mg='zoom-open'], [data-mg='more-photos']") : null;
            if (zoomBtn) {
                ev.preventDefault();
                ev.stopPropagation();
                var sourceWrap = zoomBtn.closest ? zoomBtn.closest("[data-mg='photo-wrap'], .mg-match-frame") : null;
                openLightbox(
                    zoomBtn.getAttribute("data-zoom-src"),
                    zoomBtn.getAttribute("data-zoom-label"),
                    zoomBtn.getAttribute("data-zoom-slot"),
                    sourceWrap
                );
                return;
            }
            var nvTileBtn = ev.target.closest ? ev.target.closest("[data-mg-tile-nv]") : null;
            if (nvTileBtn) {
                ev.preventDefault();
                ev.stopPropagation();
                var nvTile = nvTileBtn.closest(".mg-match-tile");
                if (nvTile) {
                    setTileNotVisible(nvTile, !nvTile.classList.contains("is-not-visible"));
                }
                return;
            }
            var reportBtn = ev.target.closest ? ev.target.closest("[data-mg-report-open]") : null;
            if (reportBtn) {
                ev.preventDefault();
                ev.stopPropagation();
                if (!reportBtn.disabled) openReportDialog(reportBtn);
                return;
            }
            var termTrigger = ev.target.closest ? ev.target.closest("[data-mg-terms-open]") : null;
            if (termTrigger) {
                ev.preventDefault();
                ev.stopPropagation();
                openTermDialog((termTrigger.closest ? termTrigger.closest(".mg-card") : null) || cardEl);
                return;
            }
            var resetBtn = ev.target.closest ? ev.target.closest("[data-mg='reset-zoom']") : null;
            if (resetBtn) {
                ev.preventDefault();
                resetPinZoom(resetBtn.closest("[data-mg='photo-wrap'], [data-mg='lightbox-wrap']"));
                return;
            }
            var lightToggle = ev.target.closest ? ev.target.closest("[data-mg='light-toggle']") : null;
            if (lightToggle) {
                ev.preventDefault();
                var scope = lightToggle.closest(".mg-photo-wrap, .mg-match-toolbar") || cardEl;
                var panel = scope.querySelector("[data-mg='light-panel']");
                if (panel) {
                    panel.hidden = !panel.hidden;
                    lightToggle.setAttribute("aria-expanded", String(!panel.hidden));
                    focusLightSlider(panel);
                }
                return;
            }
            if (ev.target.closest && ev.target.closest("[data-mg='light-reset']")) {
                ev.preventDefault();
                resetFilter();
                return;
            }
            var reviewBtn = ev.target.closest ? ev.target.closest("[data-mg='review-pin'], [data-mg='review-choice']") : null;
            if (reviewBtn) {
                ev.preventDefault();
                ev.stopPropagation();
                var reviewForm = reviewBtn.closest("form[data-mg='answer']");
                if (reviewForm) selectReviewPin(reviewForm, reviewBtn.getAttribute("data-slot"));
                return;
            }
            var backBtn = ev.target.closest ? ev.target.closest("[data-mg='back']") : null;
            if (backBtn) {
                ev.preventDefault();
                if (backBtn.getAttribute("aria-disabled") !== "true") triggerBack();
                return;
            }
            var pickBtn = ev.target.closest ? ev.target.closest("button[data-pick]") : null;
            if (pickBtn) {
                ev.preventDefault();
                var form = pickBtn.closest("form[data-mg='answer']");
                if (form) submitAnswerForm(form, { pick: pickBtn.getAttribute("data-pick") }, pickBtn);
                return;
            }
            var clearBtn = ev.target.closest ? ev.target.closest("[data-mg='clear-focus']") : null;
            if (clearBtn) {
                ev.preventDefault();
                triggerNext(clearBtn);
                return;
            }
            var exitLink = ev.target.closest ? ev.target.closest("[data-game-exit]") : null;
            if (exitLink && !ev.defaultPrevented && !(ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey)) {
                if (window.GameExitModal && typeof window.GameExitModal.open === "function") {
                    ev.preventDefault();
                    window.GameExitModal.open({
                        onConfetti: function () {
                            if (window.GameConfetti) window.GameConfetti.burst();
                        },
                    });
                    return;
                }
            }
            var resultTileFrame = ev.target.closest ? ev.target.closest(".mg-match-result-tile .mg-match-frame") : null;
            if (resultTileFrame && !(ev.target.closest && ev.target.closest("button, a[href]"))) {
                handleResultTileFrameTap(ev, resultTileFrame, openLightbox);
            }
        });

        hostEl.addEventListener("input", function (ev) {
            if (!opts.isActive || !opts.isActive()) return;
            var kind = ev.target && ev.target.getAttribute ? ev.target.getAttribute("data-mg") : "";
            if (kind === "brightness") {
                brightness = parseInt(ev.target.value, 10) || 100;
                applyFilter();
            } else if (kind === "contrast") {
                contrast = parseInt(ev.target.value, 10) || 100;
                applyFilter();
            }
        });

        hostEl.addEventListener("change", function (ev) {
            if (!opts.isActive || !opts.isActive()) return;
            var target = ev.target;
            if (!target || !target.form) return;
            if (target.name === "pick_slots") {
                if (target.checked) {
                    var tile = target.closest ? target.closest(".mg-match-tile") : null;
                    if (tile && tile.classList.contains("is-not-visible")) {
                        setTileNotVisible(tile, false);
                    }
                    var noneBox = target.form.querySelector("[data-mg='none-match']");
                    if (noneBox && noneBox.checked) {
                        noneBox.checked = false;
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
                if (elseBox) elseBox.hidden = target.value !== "none" && target.value !== "no";
                updateAnswerButton(target.form);
            }
        });

        hostEl.addEventListener("submit", function (ev) {
            if (!opts.isActive || !opts.isActive()) return;
            var form = ev.target;
            var kind = form && form.getAttribute ? form.getAttribute("data-mg") : "";
            if (!kind) return;
            ev.preventDefault();
            if (kind === "answer") {
                var by = ev.submitter || null;
                if (form.getAttribute("data-format") === "match_beetle") {
                    syncNotVisibleSlots(form);
                    var pickedSlots = form.querySelectorAll("input[name='pick_slots']:checked").length;
                    var noneMatchBox = form.querySelector("[data-mg='none-match']");
                    if (pickedSlots === 0 && !(noneMatchBox && noneMatchBox.checked)) return;
                    submitAnswerForm(form, {}, by || form.querySelector("[data-testid='mg-answer']"));
                    return;
                }
                var reviewPick = form.querySelector("input[data-mg='review-pick']");
                if (reviewPick) {
                    if (!reviewPick.value) return;
                    submitAnswerForm(form, {}, by || form.querySelector("[data-testid='mg-answer']"));
                    return;
                }
                var radios = form.querySelectorAll("input[type='radio'][name='pick']");
                var chosen = form.querySelector("input[type='radio'][name='pick']:checked");
                if (radios.length > 0 && !chosen) return;
                var wrap = form.querySelector("[data-mg='photo-wrap']");
                var needsPin = wrap && wrap.getAttribute("data-needs-pin") === "1";
                var pinX = form.querySelector("[data-mg='pin-x']");
                var pinY = form.querySelector("[data-mg='pin-y']");
                if (needsPin && (!pinX || pinX.value === "" || !pinY || pinY.value === "")) return;
                submitAnswerForm(form, {}, by || form.querySelector("[data-testid='mg-answer']"));
            } else if (kind === "next") {
                triggerNext(ev.submitter || form.querySelector("[data-testid='mg-next']"));
            } else if (kind === "flag") {
                var flagUrl = safeSameOriginUrl(form.getAttribute("action") || "");
                if (!flagUrl) return;
                var flagBtn = form.querySelector("[data-testid='mg-flag-send']");
                setButtonBusy(flagBtn, true);
                startTabLoading();
                fetch(flagUrl, {
                    method: "POST",
                    body: new FormData(form),
                    credentials: "same-origin",
                    headers: { "X-CSRFToken": readCsrfToken(form), "X-Requested-With": "XMLHttpRequest" },
                }).then(function (r) { return r.json().catch(function () { return {}; }).then(function (b) { return { ok: r.ok, body: b }; }); })
                  .then(function (res) {
                      if (!res.ok) return;
                      var box = form.closest("[data-mg='flag-box']");
                      if (box) {
                          if (typeof res.body.flag === "string") box.innerHTML = res.body.flag;
                          else {
                              box.textContent = "";
                              var note = document.createElement("p");
                              note.className = "mg-hint";
                              note.setAttribute("data-testid", "mg-flagged");
                              note.textContent = res.body.message || "Thank you. Your flag has been sent to the curators.";
                              box.appendChild(note);
                          }
                      }
                  }).finally(function () {
                      setButtonBusy(flagBtn, false);
                      stopTabLoading();
                  });
            }
        });

        function handleEscape() {
            if (embeddedFlagModalOpen()) { window.FlagRoiModal.close(); return true; }
            if (window.FlagFactModal && window.FlagFactModal.isOpen()) { window.FlagFactModal.close(); return true; }
            if (termDialog && termDialog.open) { closeTermDialog(); return true; }
            if (lightbox && lightbox.open) {
                if (!closeLightboxLightPanel()) closeLightbox();
                return true;
            }
            if (isPreviousViewOpen(prevDialog)) {
                var openPrevLight = prevDialog.querySelectorAll ? prevDialog.querySelectorAll("[data-mg='light-panel']:not([hidden])") : [];
                if (openPrevLight.length) {
                    openPrevLight.forEach(function (panel) {
                        panel.hidden = true;
                        var lScope = panel.closest(".mg-photo-wrap, .mg-match-toolbar") || prevDialog;
                        var lToggle = lScope.querySelector("[data-mg='light-toggle']");
                        if (lToggle) lToggle.setAttribute("aria-expanded", "false");
                    });
                    return true;
                }
                closePreviousDialog();
                return true;
            }
            if (closeOpenLightPanel()) return true;
            return false;
        }

        function handleKeydown(event) {
            if (event.key === "Escape") {
                if (handleEscape()) {
                    event.preventDefault();
                    return true;
                }
                return false;
            }
            var target = event.target;
            if (isTyping(target) || (target && target.tagName === "OPTION")) return false;
            if (event.key === "Backspace" && (event.shiftKey || (target && target.tagName === "SELECT"))) return false;
            var key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
            if (embeddedFlagModalOpen() || (window.FlagFactModal && window.FlagFactModal.isOpen())) return true;
            if (termDialog && termDialog.open) {
                if (isKey("terms", key)) {
                    event.preventDefault();
                    if (!event.repeat) closeTermDialog();
                }
                return true;
            }
            if (lightbox && lightbox.open) {
                if (isKey("left", key)) {
                    event.preventDefault();
                    stepLightbox(-1);
                } else if (isKey("right", key)) {
                    event.preventDefault();
                    stepLightbox(1);
                } else if (isKey("photo", key)) {
                    event.preventDefault();
                    if (!event.repeat) closeLightbox();
                } else if (isKey("light", key) && lightboxLightToggle) {
                    event.preventDefault();
                    if (!event.repeat) lightboxLightToggle.click();
                } else if (isKey("report", key) && lightboxFlagBtn && !lightboxFlagBtn.hidden) {
                    event.preventDefault();
                    if (!event.repeat) lightboxFlagBtn.click();
                }
                return true;
            }
            if (isPreviousViewOpen(prevDialog)) {
                var prevBodyEl = document.getElementById("mg-previous-body") || prevDialog;
                if (isKey("back", key) || (isKey("next", key) && !isInteractive(target))) {
                    event.preventDefault();
                    if (!event.repeat) closePreviousDialog();
                } else if (isKey("terms", key)) {
                    if (readCardTermsFrom(prevBodyEl).length > 0) {
                        event.preventDefault();
                        if (!event.repeat) openTermDialog(prevBodyEl);
                    }
                } else if (isKey("photo", key)) {
                    var prevZoomBtn = activeTileOrCardButtonFrom(prevBodyEl, "[data-mg='zoom-open']");
                    if (prevZoomBtn) {
                        event.preventDefault();
                        if (!event.repeat) {
                            var prevSrcWrap = prevZoomBtn.closest ? prevZoomBtn.closest("[data-mg='photo-wrap'], .mg-match-frame") : null;
                            openLightbox(
                                prevZoomBtn.getAttribute("data-zoom-src"),
                                prevZoomBtn.getAttribute("data-zoom-label"),
                                prevZoomBtn.getAttribute("data-zoom-slot"),
                                prevSrcWrap
                            );
                        }
                    }
                } else if (isKey("light", key)) {
                    var prevLt = prevBodyEl.querySelector("[data-mg='light-toggle']");
                    if (prevLt) {
                        event.preventDefault();
                        if (!event.repeat) prevLt.click();
                    }
                } else if (isKey("report", key)) {
                    var prevRb = activeTileOrCardButtonFrom(prevBodyEl, "[data-mg-report-open]:not(:disabled)");
                    if (prevRb) {
                        event.preventDefault();
                        if (!event.repeat) openReportDialog(prevRb);
                    }
                }
                return true;
            }
            if (busy) return true;

            if (isKey("terms", key)) {
                if (readCardTermsFrom(cardEl).length > 0) {
                    event.preventDefault();
                    if (!event.repeat) openTermDialog();
                }
                return true;
            }
            if (isKey("photo", key)) {
                var zoomBtn = activeTileOrCardButtonFrom(cardEl, "[data-mg='zoom-open']");
                if (zoomBtn) {
                    event.preventDefault();
                    if (!event.repeat) {
                        var srcWrap = zoomBtn.closest ? zoomBtn.closest("[data-mg='photo-wrap'], .mg-match-frame") : null;
                        openLightbox(
                            zoomBtn.getAttribute("data-zoom-src"),
                            zoomBtn.getAttribute("data-zoom-label"),
                            zoomBtn.getAttribute("data-zoom-slot"),
                            srcWrap
                        );
                    }
                }
                return true;
            }
            if (isKey("light", key)) {
                var lt = cardEl.querySelector("[data-mg='light-toggle']");
                if (lt) {
                    event.preventDefault();
                    if (!event.repeat) lt.click();
                }
                return true;
            }
            if (isKey("report", key)) {
                var rb = activeTileOrCardButtonFrom(cardEl, "[data-mg-report-open]:not(:disabled)");
                if (rb) {
                    event.preventDefault();
                    if (!event.repeat) openReportDialog(rb);
                }
                return true;
            }
            if (isKey("back", key)) {
                if (triggerBack()) {
                    event.preventDefault();
                }
                return true;
            }

            var answerForm = cardEl.querySelector("form[data-mg='answer']");
            if (answerForm) {
                if (answerForm.getAttribute("data-format") === "match_beetle") {
                    if (/^[1-9]$/.test(key)) {
                        var boxes = answerForm.querySelectorAll("input[name='pick_slots']");
                        var boxIdx = parseInt(key, 10) - 1;
                        if (boxes[boxIdx] && !boxes[boxIdx].disabled) {
                            event.preventDefault();
                            if (!event.repeat) {
                                boxes[boxIdx].checked = !boxes[boxIdx].checked;
                                boxes[boxIdx].dispatchEvent(new Event("change", { bubbles: true }));
                            }
                        }
                        return true;
                    }
                    if (key === "0") {
                        var noneCb = answerForm.querySelector("[data-mg='none-match']");
                        if (noneCb) {
                            event.preventDefault();
                            if (!event.repeat) {
                                noneCb.checked = !noneCb.checked;
                                noneCb.dispatchEvent(new Event("change", { bubbles: true }));
                            }
                        }
                        return true;
                    }
                } else if (/^[1-9]$/.test(key)) {
                    var idx = parseInt(key, 10) - 1;
                    var revChoices = answerForm.querySelectorAll("[data-mg='review-choice']");
                    if (revChoices.length) {
                        if (revChoices[idx]) {
                            event.preventDefault();
                            if (!event.repeat) {
                                selectReviewPin(answerForm, revChoices[idx].getAttribute("data-slot"));
                            }
                        }
                        return true;
                    }
                    var radios = answerForm.querySelectorAll("input[type='radio'][name='pick']");
                    if (radios[idx]) {
                        event.preventDefault();
                        radios[idx].checked = true;
                        radios[idx].dispatchEvent(new Event("change", { bubbles: true }));
                    }
                    return true;
                }
                var dir = isKey("up", key) ? "up" : isKey("down", key) ? "down" : isKey("left", key) ? "left" : isKey("right", key) ? "right" : "";
                if (dir) {
                    if (stepRadioChoice(answerForm, dir)) event.preventDefault();
                    return true;
                }
                if (isKey("skip", key)) {
                    var skipBtn = answerForm.querySelector("[data-testid='mg-skip']");
                    if (skipBtn && !skipBtn.disabled) {
                        event.preventDefault();
                        if (!event.repeat && Date.now() >= readyAt) submitAnswerForm(answerForm, { pick: "skip" }, skipBtn);
                    }
                    return true;
                }
                if (isKey("notVisible", key)) {
                    var nvBtn = answerForm.querySelector("[data-testid='mg-not-visible'], [data-testid='mg-cant-tell']");
                    if (nvBtn && !nvBtn.disabled) {
                        event.preventDefault();
                        if (!event.repeat && Date.now() >= readyAt) submitAnswerForm(answerForm, { pick: "not_visible" }, nvBtn);
                    }
                    return true;
                }
                if (isKey("next", key)) {
                    var isCheckboxTarget = target && target.tagName === "INPUT" && target.type === "checkbox";
                    var isReviewTarget = Boolean(target && target.closest && target.closest("[data-mg='review-pin'], [data-mg='review-choice']"));
                    var canSubmitHere = !isInteractive(target)
                        || (target.tagName === "INPUT" && target.type === "radio")
                        || ((isCheckboxTarget || isReviewTarget) && key === "Enter");
                    if (canSubmitHere) {
                        event.preventDefault();
                        if (!event.repeat && Date.now() >= readyAt) {
                            var subBtn = answerForm.querySelector("[data-testid='mg-answer']");
                            if (subBtn && !subBtn.disabled) submitAnswerForm(answerForm, {}, subBtn);
                        }
                    }
                    return true;
                }
                return false;
            }

            var nextBtn = cardEl.querySelector("[data-testid='mg-next']");
            if (nextBtn && isKey("next", key) && !isInteractive(target)) {
                event.preventDefault();
                if (!event.repeat) {
                    triggerNext(nextBtn);
                }
                return true;
            }
            return false;
        }

        return {
            mountHtml: mountHtml,
            handleKeydown: handleKeydown,
            handleEscape: handleEscape,
            openPrevious: function () {
                var opened = openPreviousDialogWith(lastResultHtml);
                if (opened) applyFilter();
                return opened;
            },
            closePrevious: closePreviousDialog,
            isPreviousOpen: function () { return isPreviousViewOpen(prevDialog); },
            hasPrevious: function () { return Boolean(lastResultHtml); },
            syncBackButton: syncBackButton,
        };
    }

    var mgLightPointerInside = false;
    var mgLbLightDismissedOnDown = false;
    var mgLbSkipBackdropClose = false;
    var mgLbPointerDownOnBackdrop = null;
    var mgLastTileTouchAt = 0;

    function handleResultTileFrameTap(event, frame, openLightboxFn) {
        var tile = frame && frame.closest ? frame.closest(".mg-match-result-tile") : null;
        if (tile && (Date.now() - mgLastTileTouchAt) < 800) {
            mgLastTileTouchAt = 0;
            event.preventDefault();
            tile.classList.toggle("is-veil-off");
            return true;
        }
        var tileZoomBtn = frame ? frame.querySelector("[data-mg='zoom-open']") : null;
        if (tileZoomBtn && typeof openLightboxFn === "function") {
            event.preventDefault();
            openLightboxFn(
                tileZoomBtn.getAttribute("data-zoom-src"),
                tileZoomBtn.getAttribute("data-zoom-label"),
                tileZoomBtn.getAttribute("data-zoom-slot"),
                frame
            );
            return true;
        }
        return false;
    }

    function closeMorphLightPanelsOnOutside(event) {
        if (typeof document.querySelectorAll !== "function") {
            return;
        }
        var target = event.target;
        if (event.type === "pointerdown") {
            if (event.pointerType === "touch" && target && target.closest && target.closest(".mg-match-result-tile .mg-match-frame") && !target.closest("button, a[href]")) {
                mgLastTileTouchAt = Date.now();
            } else if (event.pointerType !== "touch") {
                mgLastTileTouchAt = 0;
            }
            var activeLb = document.getElementById("mg-lightbox");
            if (activeLb && activeLb.open) {
                mgLbPointerDownOnBackdrop = (
                    target === activeLb
                    || Boolean(target && target.classList && target.classList.contains("mg-lightbox-body"))
                );
            } else {
                mgLbPointerDownOnBackdrop = null;
            }
        }
        var openPanels = document.querySelectorAll("[data-mg='light-panel']:not([hidden])");
        if (!openPanels.length) {
            mgLightPointerInside = false;
            if (event.type === "pointerdown") {
                mgLbLightDismissedOnDown = false;
                mgLbSkipBackdropClose = false;
            }
            return;
        }
        var inside = Boolean(target && target.closest && target.closest("[data-mg='light-panel'], [data-mg='light-toggle']"));
        if (event.type === "pointerdown") {
            mgLightPointerInside = inside;
            mgLbLightDismissedOnDown = false;
            mgLbSkipBackdropClose = false;
            if (!inside) {
                openPanels.forEach(function (panel) {
                    if (panel.closest && panel.closest(".mg-lightbox")) {
                        mgLbLightDismissedOnDown = true;
                        mgLbSkipBackdropClose = true;
                    }
                    panel.hidden = true;
                    var scope = panel.closest(".mg-photo-wrap, .mg-match-toolbar, .mg-lightbox-body, .mg-lightbox") || panel.parentElement || document;
                    var toggle = scope.querySelector("[data-mg='light-toggle']");
                    if (toggle) toggle.setAttribute("aria-expanded", "false");
                });
            }
            return;
        }
        var wasInside = mgLightPointerInside;
        mgLightPointerInside = false;
        if (wasInside && !inside) {
            mgLbSkipBackdropClose = true;
        }
        if (!inside && !wasInside) {
            openPanels.forEach(function (panel) {
                if (panel.closest && panel.closest(".mg-lightbox")) {
                    mgLbSkipBackdropClose = true;
                }
                panel.hidden = true;
                var scope = panel.closest(".mg-photo-wrap, .mg-match-toolbar, .mg-lightbox-body, .mg-lightbox") || panel.parentElement || document;
                var toggle = scope.querySelector("[data-mg='light-toggle']");
                if (toggle) toggle.setAttribute("aria-expanded", "false");
            });
        }
    }
    if (typeof document.addEventListener === "function") {
        document.addEventListener("pointerdown", closeMorphLightPanelsOnOutside, true);
        document.addEventListener("click", closeMorphLightPanelsOnOutside, true);
    }

    window.MorphGameCard = {
        createHost: createEmbeddedHost,
        openPrevious: openPreviousDialogWith,
        closePrevious: closePreviousDialog,
        isPreviousOpen: isPreviousViewOpen,
    };

    var root = document.getElementById("morph-game");
    if (!root) {
        return;
    }

    root.classList.toggle("has-kbd", HAS_KEYBOARD);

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
    var goalShort = document.getElementById("mg-goal-short");
    var levelBar = document.getElementById("mg-level-bar");
    var lightbox = document.getElementById("mg-lightbox");
    var lightboxViewport = document.getElementById("mg-lightbox-viewport");
    var lightboxCanvas = document.getElementById("mg-lightbox-canvas");
    var lightboxImg = document.getElementById("mg-lightbox-img");
    var lightboxOverlay = document.getElementById("mg-lightbox-overlay");
    var lightboxTitle = document.getElementById("mg-lightbox-title");
    var lightboxCount = document.getElementById("mg-lightbox-count");
    var lightboxPrev = document.getElementById("mg-lightbox-prev");
    var lightboxNext = document.getElementById("mg-lightbox-next");
    var lightboxReset = document.getElementById("mg-lightbox-reset");
    var lightboxFlagBtn = document.getElementById("mg-lightbox-flag");
    var lightboxLightPanel = document.getElementById("mg-lightbox-light-panel");
    var lightboxLightToggle = document.getElementById("mg-lightbox-light-toggle");
    var termDialog = document.getElementById("mg-term-dialog");
    var termList = document.getElementById("mg-term-list");
    var prevDialog = document.getElementById("mg-previous-dialog");

    var pathname = (window.location && window.location.pathname) || "";
    var routeSubmode = /\/morphology\/locate\/?$/i.test(pathname)
        ? "locate"
        : (/\/morphology\/pair\/?$/i.test(pathname) ? "match" : "");

    var lightboxZoom = null;

    var shownAt = Date.now();
    var readyAt = Date.now() + MASH_GUARD_MS;
    var pressed = null;
    var busy = false;
    var activeLightboxSlot = null;
    var activeLightboxSourceWrap = null;
    var activeLightboxScope = null;
    var activeLightboxGallery = [];
    var activeLightboxIndex = 0;
    var brightness = 100;
    var contrast = 100;
    var lastResultHtml = "";
    var resultHistory = [];
    var MAX_RESULT_HISTORY = 2;
    var resetActiveFocus = function () {};

    var prefetchGen = 0;
    var prefetchedBody = null;
    var prefetchedPromise = null;
    var prefetchAbort = null;

    // Scroll active Morphology sub-mode pill into view on desktop and mobile so it is never clipped
    var activeSubmodeBtn = root.querySelector(".mg-submode-active");
    if (activeSubmodeBtn && typeof activeSubmodeBtn.scrollIntoView === "function") {
        try {
            activeSubmodeBtn.scrollIntoView({ inline: "center", block: "nearest" });
        } catch (err) {
            activeSubmodeBtn.scrollIntoView();
        }
    }

    function submodePageTitle(sub) {
        if (sub === "locate") return "Morphology Map";
        if (sub === "match" || sub === "pair") return "Morphology Picker";
        return "Morphology";
    }

    function syncPageTitle(sub) {
        var nextTitle = submodePageTitle(sub);
        var h1 = root.querySelector(".mg-header-center .page-title");
        if (h1) {
            h1.textContent = nextTitle;
        }
        if (typeof document.title === "string" && document.title.indexOf(" | ") !== -1) {
            document.title = nextTitle + document.title.slice(document.title.indexOf(" | "));
        }
    }

    function csrfToken() {
        return readCsrfToken(root);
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
        if (goalShort && isFinite(today) && isFinite(goal)) {
            goalShort.textContent = String(today) + " of " + String(goal);
        }
        if (goalFlame) {
            goalFlame.className = "fi fi-rr-flame scale-" + step;
        }
        if (goalChip) {
            var wasLit = goalChip.classList.contains("mg-goal-met");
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
                if (!wasLit) {
                    goalChip.classList.remove("pop");
                    void goalChip.offsetWidth;
                    goalChip.classList.add("pop");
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
        if (window.GameProgressPopover && typeof window.GameProgressPopover.update === "function") {
            window.GameProgressPopover.update(prog);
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

    function applyPhotoFilter() {
        syncActivePhotoFilter = applyPhotoFilter;
        var val = (brightness === 100 && contrast === 100)
            ? ""
            : ("brightness(" + brightness + "%) contrast(" + contrast + "%)");
        var activePrev = prevDialog || document.getElementById("mg-previous-dialog");
        var scopes = [root];
        if (activePrev && (!root.contains || !root.contains(activePrev))) {
            scopes.push(activePrev);
        }
        scopes.forEach(function (scope) {
            if (!scope) return;
            if (val) {
                scope.style.setProperty("--mg-photo-filter", val);
            } else {
                scope.style.removeProperty("--mg-photo-filter");
            }
            scope.querySelectorAll("[data-mg='light-toggle']").forEach(function (btn) {
                btn.classList.toggle("is-on", brightness !== 100 || contrast !== 100);
            });
            scope.querySelectorAll("[data-mg='brightness']").forEach(function (el) {
                if (String(el.value) !== String(brightness)) {
                    el.value = String(brightness);
                }
            });
            scope.querySelectorAll("[data-mg='contrast']").forEach(function (el) {
                if (String(el.value) !== String(contrast)) {
                    el.value = String(contrast);
                }
            });
        });
    }
    syncActivePhotoFilter = applyPhotoFilter;

    function resetPhotoFilter() {
        brightness = 100;
        contrast = 100;
        applyPhotoFilter();
    }

    function findReportTriggerForSlot(slot, scopeEl, allowDisabled) {
        var scope = scopeEl || card;
        if (!scope) {
            return null;
        }
        var hasSlot = slot !== null && slot !== undefined && String(slot) !== "";
        var wanted = hasSlot ? String(slot) : "";
        var sel = allowDisabled ? "[data-mg-report-open]" : "[data-mg-report-open]:not(:disabled)";
        var btns = scope.querySelectorAll(sel);
        if (hasSlot) {
            for (var i = 0; i < btns.length; i += 1) {
                if ((btns[i].getAttribute("data-slot") || "0") === wanted) {
                    return btns[i];
                }
            }
            return null;
        }
        for (var j = 0; j < btns.length; j += 1) {
            if ((btns[j].getAttribute("data-slot") || "0") === "0") {
                return btns[j];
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

    function syncLightboxSlide() {
        var item = activeLightboxGallery[activeLightboxIndex] || activeLightboxGallery[0];
        if (!item || !lightboxImg) {
            return;
        }
        var total = activeLightboxGallery.length;
        var activePhoto = item.photo || 0;
        if (lightboxZoom) {
            lightboxZoom.reset();
        }
        lightboxImg.src = item.src;
        lightboxImg.alt = activeLightboxIndex === 0 ? "Beetle photo in question" : "Other view of same specimen";
        if (lightboxCount) {
            var counterText = formatGalleryCounter(activeLightboxIndex, total);
            lightboxCount.textContent = counterText;
            lightboxCount.hidden = !counterText;
            lightboxCount.classList.toggle("is-primary", activeLightboxIndex === 0 && total > 1);
        }
        var hasMany = total > 1;
        if (lightboxPrev) {
            lightboxPrev.hidden = !hasMany;
        }
        if (lightboxNext) {
            lightboxNext.hidden = !hasMany;
        }
        if (lightboxFlagBtn) {
            var matchingTrigger = findReportTriggerForSlot(activeLightboxSlot, activeLightboxScope, activePhoto > 0);
            var canFlag = Boolean(matchingTrigger) && (activePhoto === 0 || !isExtraPhotoFlagged(matchingTrigger, activeLightboxSlot, activePhoto, activeLightboxScope));
            lightboxFlagBtn.hidden = !canFlag;
        }
        if (lightboxOverlay) {
            if (activeLightboxIndex === 0 && activeLightboxSourceWrap && window.MorphPinOverlay) {
                window.MorphPinOverlay.syncLightboxOverlay(activeLightboxSourceWrap, lightboxCanvas, lightboxOverlay, 1);
                if (typeof requestAnimationFrame === "function") {
                    requestAnimationFrame(function () {
                        if (lightbox.open && activeLightboxIndex === 0 && activeLightboxSourceWrap && lightboxOverlay && window.MorphPinOverlay) {
                            var scale = lightboxZoom && typeof lightboxZoom.scale === "function" ? lightboxZoom.scale() : 1;
                            window.MorphPinOverlay.updateLightboxCommunityPins(
                                activeLightboxSourceWrap,
                                lightboxCanvas,
                                lightboxOverlay,
                                scale
                            );
                        }
                    });
                }
            } else {
                if (window.MorphPinOverlay) {
                    window.MorphPinOverlay.clearLightboxOverlay(lightboxOverlay);
                }
                lightboxOverlay.hidden = true;
            }
        }
    }

    function stepLightbox(delta) {
        if (activeLightboxGallery.length <= 1) {
            return;
        }
        activeLightboxIndex = (activeLightboxIndex + delta + activeLightboxGallery.length) % activeLightboxGallery.length;
        syncLightboxSlide();
    }

    function readStandaloneTaxonomy(scopeEl, slot) {
        if (!scopeEl || typeof scopeEl.querySelector !== "function") {
            return null;
        }
        var holder = scopeEl.querySelector("[data-mg-taxonomy-json]");
        var scriptEl = holder ? (holder.querySelector("script") || holder) : null;
        if (!scriptEl || !scriptEl.textContent) {
            return null;
        }
        try {
            var parsed = JSON.parse(scriptEl.textContent);
            if (!parsed || typeof parsed !== "object") {
                return null;
            }
            var hasSlot = slot !== undefined && slot !== null && String(slot) !== "";
            var key = hasSlot ? String(slot) : "0";
            var tax = Object.prototype.hasOwnProperty.call(parsed, key) ? parsed[key] : null;
            return tax && tax.has_any && Array.isArray(tax.ranks) ? tax : null;
        } catch (_err) {
            return null;
        }
    }

    function renderStandaloneLightboxTaxonomy(tax) {
        renderDarkLightboxTaxonomy(document.getElementById("mg-lb-taxonomy"), lightbox, tax);
    }

    function openLightbox(src, title, slot, sourceWrap) {
        if (!lightbox || !lightboxImg) {
            return;
        }
        activeLightboxSlot = (slot !== undefined && slot !== null && String(slot) !== "") ? String(slot) : "";
        activeLightboxScope = (sourceWrap && sourceWrap.closest ? sourceWrap.closest(".mg-card") : null) || card;
        var gallery = buildLightboxGallery(src, activeLightboxSlot, activeLightboxScope);
        if (!gallery.length) {
            return;
        }
        closeLightboxLightPanel();
        activeLightboxGallery = gallery;
        activeLightboxIndex = 0;
        activeLightboxSourceWrap = (
            sourceWrap
            && !sourceWrap.classList.contains("mg-match-frame")
            && (
                (sourceWrap.closest && sourceWrap.closest("[data-testid='mg-result']"))
                || sourceWrap.getAttribute("data-pin-review") === "1"
            )
        ) ? sourceWrap : null;
        if (lightboxTitle) {
            lightboxTitle.textContent = title || "Inspect specimen";
        }
        renderStandaloneLightboxTaxonomy(readStandaloneTaxonomy(activeLightboxScope, activeLightboxSlot));
        if (typeof lightbox.showModal === "function") {
            if (!lightbox.open) {
                lightbox.showModal();
            }
        } else {
            lightbox.setAttribute("open", "");
        }
        syncLightboxSlide();
        for (var i = 1; i < activeLightboxGallery.length; i += 1) {
            if (activeLightboxGallery[i].src) {
                loadDecoded(activeLightboxGallery[i].src).catch(function () {});
            }
        }
    }

    function closeLightbox() {
        if (!lightbox) {
            return;
        }
        closeLightboxLightPanel();
        renderStandaloneLightboxTaxonomy(null);
        activeLightboxSourceWrap = null;
        activeLightboxScope = null;
        activeLightboxGallery = [];
        activeLightboxIndex = 0;
        if (lightboxOverlay) {
            if (window.MorphPinOverlay) {
                window.MorphPinOverlay.clearLightboxOverlay(lightboxOverlay);
            }
            lightboxOverlay.hidden = true;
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
                clickToToggle: false,
                onZoom: function (scale) {
                    if (activeLightboxIndex === 0 && activeLightboxSourceWrap && lightboxOverlay && window.MorphPinOverlay) {
                        window.MorphPinOverlay.updateLightboxCommunityPins(
                            activeLightboxSourceWrap,
                            lightboxCanvas,
                            lightboxOverlay,
                            scale
                        );
                    } else if (lightboxOverlay && activeLightboxIndex > 0) {
                        if (window.MorphPinOverlay) {
                            window.MorphPinOverlay.clearLightboxOverlay(lightboxOverlay);
                        }
                        lightboxOverlay.hidden = true;
                    }
                },
            });
        }
        if (lightboxImg) {
            lightboxImg.addEventListener("load", function () {
                if (activeLightboxIndex === 0 && activeLightboxSourceWrap && lightboxOverlay && window.MorphPinOverlay) {
                    var scale = lightboxZoom && typeof lightboxZoom.scale === "function" ? lightboxZoom.scale() : 1;
                    window.MorphPinOverlay.updateLightboxCommunityPins(
                        activeLightboxSourceWrap,
                        lightboxCanvas,
                        lightboxOverlay,
                        scale
                    );
                } else if (lightboxOverlay && activeLightboxIndex > 0) {
                    if (window.MorphPinOverlay) {
                        window.MorphPinOverlay.clearLightboxOverlay(lightboxOverlay);
                    }
                    lightboxOverlay.hidden = true;
                }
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
                var active = activeLightboxGallery[activeLightboxIndex] || activeLightboxGallery[0];
                var photoIdx = active ? (active.photo || 0) : 0;
                var trig = findReportTriggerForSlot(activeLightboxSlot, activeLightboxScope, photoIdx > 0);
                closeLightbox();
                if (trig) {
                    openReportDialog(trig, { photo: photoIdx });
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
            var isBackdrop = (
                event.target === lightbox
                || Boolean(event.target && event.target.classList && event.target.classList.contains("mg-lightbox-body"))
            );
            if (isBackdrop) {
                if (mgLbLightDismissedOnDown || mgLbSkipBackdropClose) {
                    mgLbLightDismissedOnDown = false;
                    mgLbSkipBackdropClose = false;
                    mgLbPointerDownOnBackdrop = null;
                    return;
                }
                var startedOnBackdrop = mgLbPointerDownOnBackdrop;
                mgLbPointerDownOnBackdrop = null;
                if (startedOnBackdrop !== false) {
                    closeLightbox();
                }
                return;
            }
            if (event.target.closest && event.target.closest("[data-mg='lb-prev']")) {
                event.preventDefault();
                stepLightbox(-1);
                return;
            }
            if (event.target.closest && event.target.closest("[data-mg='lb-next']")) {
                event.preventDefault();
                stepLightbox(1);
            }
        });
        bindLightboxSwipe(
            lightbox,
            function () { return lightboxZoom; },
            closeLightbox,
            function (delta) {
                if (activeLightboxGallery.length <= 1) return false;
                stepLightbox(delta);
                return true;
            }
        );
    }

    function readCardTerms(scopeEl) {
        return readCardTermsFrom(scopeEl || card);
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

    function openTermDialog(scopeEl) {
        if (!termDialog || !termList) {
            return;
        }
        var terms = readCardTerms(scopeEl);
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

    function flagModalOpen() {
        return Boolean(window.FlagRoiModal && window.FlagRoiModal.isOpen());
    }

    function openReportDialog(trigger, extraOpts) {
        if (!trigger || !window.FlagRoiModal) {
            return;
        }
        var scopeEl = (trigger.closest ? trigger.closest(".mg-card") : null) || card;
        var rowId = trigger.getAttribute("data-row-id") || "";
        if (!rowId && scopeEl) {
            var idInput = scopeEl.querySelector("input[name='id']");
            rowId = idInput ? idInput.value : "";
        }
        if (!rowId) {
            return;
        }
        var slot = trigger.getAttribute("data-slot") || "0";
        var answered = trigger.getAttribute("data-answered") === "1";
        var photoIdx = (extraOpts && extraOpts.photo) ? (parseInt(extraOpts.photo, 10) || 0) : 0;
        var actionUrl = safeSameOriginUrl(root.getAttribute("data-report-image-url") || "");
        if (!actionUrl) {
            return;
        }
        var payload = photoIdx > 0 ? { id: rowId, slot: slot, photo: photoIdx } : { id: rowId, slot: slot };

        window.FlagRoiModal.open({
            url: actionUrl,
            payload: payload,
            contentType: "form",
            includeWrongName: answered,
            onSuccess: function (body) {
                if (photoIdx > 0) {
                    recordFlaggedExtraPhoto(trigger, slot, photoIdx, scopeEl);
                    showToast({
                        kind: "notice",
                        title: "Photo flagged",
                        text: "Sent to curators for review.",
                        icon: "fi-rr-flag",
                    }, 0);
                    return;
                }
                if (body && body.advance) {
                    clearPrefetch();
                    show(body);
                    showToast({
                        kind: "notice",
                        title: "Photo flagged",
                        text: "Sent to curators for review.",
                        icon: "fi-rr-flag",
                    }, 0);
                } else {
                    markTriggerFlagged(trigger, body && body.slot !== undefined ? body.slot : slot, scopeEl);
                    showToast({
                        kind: "notice",
                        title: "Photo flagged",
                        text: "Sent to curators for review.",
                        icon: "fi-rr-flag",
                    }, 0);
                }
            },
        });
    }

    function markTriggerFlagged(trigger, slot, scopeEl) {
        var scope = scopeEl || (trigger && trigger.closest ? trigger.closest(".mg-card") : null) || card;
        recordFlaggedPhotoSlot(trigger, slot, scope);
        var targets = [];
        if (trigger && trigger.isConnected) {
            targets.push(trigger);
        }
        if (scope) {
            scope.querySelectorAll("[data-mg-report-open]").forEach(function (btn) {
                if ((btn.getAttribute("data-slot") || "0") === String(slot) && targets.indexOf(btn) === -1) {
                    targets.push(btn);
                }
            });
        }
        targets.forEach(markPhotoButtonFlagged);
    }

    function showToast(ev, delay) {
        if (!ev || !window.GamePopups) {
            return;
        }
        window.GamePopups.show(ev, { container: toasts, delay: delay || 0 });
    }

    function showEvents(events) {
        if (!Array.isArray(events) || !events.length) {
            return;
        }
        if (window.GameProgressPopover && typeof window.GameProgressPopover.recordEvents === "function") {
            window.GameProgressPopover.recordEvents(events);
        }
        if (window.GamePopups) {
            window.GamePopups.showAll(events, { container: toasts });
        }
        if (window.GameConfetti) {
            events.forEach(function (ev) {
                window.GameConfetti.forEvent(ev);
            });
        }
    }

    function post(form, extra, signal, silent) {
        var data = new FormData(form);
        Object.keys(extra || {}).forEach(function (name) {
            data.set(name, extra[name]);
        });
        var actionUrl = safeSameOriginUrl(form.action);
        if (!actionUrl) {
            return Promise.reject(new Error("Invalid form action URL"));
        }
        var headers = { "X-Requested-With": "XMLHttpRequest" };
        if (silent) {
            headers["X-Background-Prefetch"] = "1";
        }
        var fetchOpts = {
            method: "POST",
            body: data,
            credentials: "same-origin",
            headers: headers,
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
        prefetchedPromise = post(filterForm, {}, ctrl ? ctrl.signal : null, true).then(function (body) {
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

    if (prevDialog) {
        var prevCloseBtn = document.getElementById("mg-previous-close");
        var prevDoneBtn = document.getElementById("mg-previous-done");
        if (prevCloseBtn) prevCloseBtn.addEventListener("click", closePreviousDialog);
        if (prevDoneBtn) prevDoneBtn.addEventListener("click", closePreviousDialog);
        prevDialog.addEventListener("click", function (event) {
            if (event.target === prevDialog && typeof prevDialog.showModal === "function") {
                closePreviousDialog();
                return;
            }
            if (event.target && event.target.closest && event.target.closest("[data-mg-previous-close]")) {
                event.preventDefault();
                closePreviousDialog();
            }
        });
    }

    function recordResultHtml(html) {
        if (!html || !card) {
            return;
        }
        var resEl = card.querySelector("[data-testid='mg-result']");
        var rowId = resEl ? String(resEl.getAttribute("data-mg-row-id") || "") : "";
        var existingIdx = -1;
        if (rowId) {
            for (var i = 0; i < resultHistory.length; i += 1) {
                if (resultHistory[i].rowId === rowId) {
                    existingIdx = i;
                    break;
                }
            }
        }
        if (existingIdx !== -1) {
            resultHistory[existingIdx].html = html;
        } else {
            resultHistory.push({ rowId: rowId, html: html });
            if (resultHistory.length > MAX_RESULT_HISTORY) {
                resultHistory.shift();
            }
        }
        lastResultHtml = html;
    }

    function reviewableHistoryLength() {
        var onResult = Boolean(card && card.querySelector("[data-testid='mg-result']"));
        return onResult ? Math.max(0, resultHistory.length - 1) : resultHistory.length;
    }

    function earlierResultHtml() {
        var total = reviewableHistoryLength();
        if (total > 0) {
            return resultHistory[total - 1].html;
        }
        var onResult = Boolean(card && card.querySelector("[data-testid='mg-result']"));
        return onResult ? "" : lastResultHtml;
    }

    function openStandalonePrevious() {
        var html = earlierResultHtml();
        if (!html) {
            return false;
        }
        var opened = openPreviousDialogWith(html);
        if (opened) {
            applyPhotoFilter();
        }
        return opened;
    }

    function syncBackButton() {
        if (!card) return;
        var backBtn = card.querySelector("[data-testid='mg-back']");
        if (backBtn) {
            var hasBack = Boolean(earlierResultHtml());
            backBtn.setAttribute("aria-disabled", hasBack ? "false" : "true");
            if (backBtn.classList && backBtn.classList.contains("mg-empty-back")) {
                backBtn.hidden = !hasBack;
            }
        }
    }

    function show(body, showOpts) {
        showOpts = showOpts || {};
        if (body.card !== undefined && card) {
            // Card HTML is trusted server-rendered Django template fragment
            card.innerHTML = body.card;
            shownAt = Date.now();
            readyAt = shownAt + MASH_GUARD_MS;
            var isResultCard = Boolean(card.querySelector("[data-testid='mg-result']"));
            if (showOpts.keepFilter || isResultCard) {
                applyPhotoFilter();
            } else {
                resetPhotoFilter();
            }
            upgradeProgressivePhotos(card);
            positionServerPins(card);
            initCardZoomables(card);
            applyFlaggedStateIn(card);
            if (isResultCard) {
                recordResultHtml(body.card);
            }
            syncBackButton();
            if (stage && stage.scrollTop > 0) {
                stage.scrollTop = 0;
            }
            if (card.querySelector("[data-mg='next']")) {
                prefetchNext();
            }
            if (typeof document.dispatchEvent === "function" && typeof CustomEvent === "function") {
                document.dispatchEvent(new CustomEvent("game:item-shown"));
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
        if (window.GameConfetti) {
            if (body.celebrate) {
                window.GameConfetti.burst(body.celebrate);
            } else if (body.celebrate === undefined && typeof body.points === "number" && body.points > 0) {
                window.GameConfetti.celebrateForPoints({ points: body.points });
            }
        }
        if (body.events && body.events.length) {
            showEvents(body.events);
        }
    }

    function fail(form, message, retryFn) {
        var text = message || "Could not reach the server. Please try again.";
        var box = (form && form.querySelector ? form.querySelector(".mg-error") : null) || (card && card.querySelector(".mg-error"));
        if (box) {
            renderInlineError(box, text, retryFn);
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
        var activeBtn = triggerBtn || (form.getAttribute && form.getAttribute("data-mg") === "answer" ? resolveAnswerTrigger(form, extra, null) : null);
        var prevErr = (form.querySelector ? form.querySelector(".mg-error") : null) || (card && card.querySelector(".mg-error"));
        if (prevErr) {
            prevErr.textContent = "";
            prevErr.hidden = true;
        }
        busy = true;
        startTabLoading();
        if (card) {
            card.setAttribute("aria-busy", "true");
        }
        if (form.setAttribute) {
            form.setAttribute("aria-busy", "true");
        }
        setButtonBusy(activeBtn, true);
        function retry() {
            send(form, extra, done, activeBtn);
        }
        post(form, extra).then(function (body) {
            if (body.ok) {
                if (
                    form.getAttribute
                    && form.getAttribute("data-mg") === "answer"
                    && window.GameProgressPopover
                    && typeof window.GameProgressPopover.recordAnswer === "function"
                ) {
                    if (body.progress) {
                        window.GameProgressPopover.recordAnswer(true);
                    } else if (extra && extra.pick === "skip") {
                        window.GameProgressPopover.recordAnswer(false);
                    }
                }
                done(body);
            } else {
                fail(form, body.error, body.status >= 500 ? retry : null);
            }
        }).catch(function () {
            fail(form, "", retry);
        }).then(function () {
            busy = false;
            setButtonBusy(activeBtn, false);
            stopTabLoading();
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
        var activeBtn = triggerBtn || (card ? card.querySelector("[data-testid='mg-next']") : null);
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
            setButtonBusy(activeBtn, true);
            startTabLoading();
            if (card) {
                card.setAttribute("aria-busy", "true");
            }
            pending.then(function (result) {
                busy = false;
                setButtonBusy(activeBtn, false);
                stopTabLoading();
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
                    requestNextCard({}, activeBtn);
                }
            });
            return;
        }
        requestNextCard({}, activeBtn);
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

    // Delegated click handler inside #morph-game
    root.addEventListener("click", function (event) {
        // 1. Info dialog footer actions (Take walkthrough & Cookie settings)
        var tourOpenBtn = event.target.closest ? event.target.closest("[data-mg-tour-open]") : null;
        if (tourOpenBtn) {
            event.preventDefault();
            var infoDlgForTour = document.getElementById("mg-info-dialog");
            if (infoDlgForTour) {
                if (typeof infoDlgForTour.close === "function" && infoDlgForTour.open) infoDlgForTour.close();
                else infoDlgForTour.removeAttribute("open");
            }
            if (window.gameTour && typeof window.gameTour.open === "function") {
                window.gameTour.open();
            }
            return;
        }
        var consentBtn = event.target.closest ? event.target.closest("[data-open-consent]") : null;
        if (consentBtn) {
            var infoDlgForConsent = document.getElementById("mg-info-dialog");
            if (infoDlgForConsent && infoDlgForConsent.contains(consentBtn)) {
                if (typeof infoDlgForConsent.close === "function" && infoDlgForConsent.open) infoDlgForConsent.close();
                else infoDlgForConsent.removeAttribute("open");
            }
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
            syncPageTitle(val);
            requestNextCard({ submode: val });
            return;
        }

        // 3. Lightbox zoom and specimen gallery trigger (must stop propagation inside Morphology Picker <label>)
        var zoomBtn = event.target.closest ? event.target.closest("[data-mg='zoom-open'], [data-mg='more-photos']") : null;
        if (zoomBtn) {
            event.preventDefault();
            event.stopPropagation();
            openLightbox(
                zoomBtn.getAttribute("data-zoom-src"),
                zoomBtn.getAttribute("data-zoom-label"),
                zoomBtn.getAttribute("data-zoom-slot"),
                zoomBtn.closest("[data-mg='photo-wrap'], .mg-match-frame")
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
            openTermDialog((termTrigger.closest ? termTrigger.closest(".mg-card") : null) || card);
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
            var scope = lightToggle.closest(".mg-photo-wrap, .mg-match-toolbar, .mg-lightbox-body, .mg-lightbox") || card || root;
            var panel = scope.querySelector("[data-mg='light-panel']");
            if (panel) {
                panel.hidden = !panel.hidden;
                lightToggle.setAttribute("aria-expanded", String(!panel.hidden));
                focusLightSlider(panel);
            }
            return;
        }
        var lightReset = event.target.closest ? event.target.closest("[data-mg='light-reset']") : null;
        if (lightReset) {
            event.preventDefault();
            resetPhotoFilter();
            return;
        }

        // 6. Clear focus from empty card (keep dedicated Morphology Map / Morphology Picker route mode intact)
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
            syncPageTitle(routeSubmode);
            requestNextCard({ submode: routeSubmode, region: "", group: "" }, clearFocusBtn);
            return;
        }

        // 6x. Unified Exit links routed through #recap modal
        var exitLink = event.target.closest ? event.target.closest("[data-game-exit]") : null;
        if (exitLink && !event.defaultPrevented && !(event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)) {
            if (window.GameExitModal && typeof window.GameExitModal.open === "function") {
                event.preventDefault();
                window.GameExitModal.open({
                    onConfetti: function () {
                        if (window.GameConfetti) {
                            window.GameConfetti.burst();
                        }
                    },
                });
                return;
            }
        }

        // 6a. Peer-review numbered candidate pins (photo pin or sidebar choice)
        var reviewChoiceBtn = event.target.closest ? event.target.closest("[data-mg='review-pin'], [data-mg='review-choice']") : null;
        if (reviewChoiceBtn) {
            event.preventDefault();
            event.stopPropagation();
            var reviewForm = reviewChoiceBtn.closest("form[data-mg='answer']");
            if (reviewForm) {
                selectReviewPin(reviewForm, reviewChoiceBtn.getAttribute("data-slot"));
            }
            return;
        }

        // 6b. Back (previous round) button
        var backBtn = event.target.closest ? event.target.closest("[data-mg='back']") : null;
        if (backBtn) {
            event.preventDefault();
            if (backBtn.getAttribute("aria-disabled") !== "true") {
                openStandalonePrevious();
            }
            return;
        }

        // 6c. Direct Skip / Not visible action buttons (type="button" so Submit stays sole type="submit")
        var pickActionBtn = event.target.closest ? event.target.closest("button[data-pick]") : null;
        if (pickActionBtn) {
            event.preventDefault();
            var pickForm = pickActionBtn.closest("form[data-mg='answer']");
            if (pickForm && Date.now() >= readyAt) {
                clearPrefetch();
                send(
                    pickForm,
                    { seconds: String(Math.round((Date.now() - shownAt) / 1000)), pick: pickActionBtn.getAttribute("data-pick") },
                    show,
                    pickActionBtn
                );
            }
            return;
        }

        var resultTileFrame = event.target.closest ? event.target.closest(".mg-match-result-tile .mg-match-frame") : null;
        if (resultTileFrame && !(event.target.closest && event.target.closest("button, a[href]"))) {
            if (handleResultTileFrameTap(event, resultTileFrame, openLightbox)) {
                return;
            }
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

    // Selection changes (Morphology Map radios + Morphology Picker checkboxes & None of the visible beetles match)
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
        var by = event.submitter || (pressed && form.contains && form.contains(pressed) ? pressed : null);
        pressed = null;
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
                var reviewPickInput = form.querySelector("input[data-mg='review-pick']");
                if (reviewPickInput) {
                    if (!reviewPickInput.value) {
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
            }
            clearPrefetch();
            send(form, extra, show, by || resolveAnswerTrigger(form, extra, null));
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
    });

    function closeOpenLightPanel() {
        var scopes = [];
        if (isPreviousViewOpen(prevDialog)) {
            scopes.push(prevDialog);
        }
        if (card) {
            scopes.push(card);
        }
        for (var i = 0; i < scopes.length; i += 1) {
            var panel = scopes[i].querySelector("[data-mg='light-panel']:not([hidden])");
            if (panel) {
                panel.hidden = true;
                var scope = panel.closest(".mg-photo-wrap, .mg-match-toolbar") || scopes[i];
                var toggle = scope.querySelector("[data-mg='light-toggle']");
                if (toggle) {
                    toggle.setAttribute("aria-expanded", "false");
                }
                return true;
            }
        }
        return false;
    }

    function activeTileOrCardButton(selector) {
        return activeTileOrCardButtonFrom(card, selector);
    }

    // Lone Ctrl tap toggles Back (previous round), matching game_play.html
    var ctrlAlone = false;
    document.addEventListener("keydown", function (event) {
        ctrlAlone = event.key === "Control" && !event.repeat ? true : (event.key === "Control" && ctrlAlone);
    }, true);
    document.addEventListener("keyup", function (event) {
        if (event.key !== "Control" || !ctrlAlone) {
            return;
        }
        ctrlAlone = false;
        if (isTyping(event.target)) {
            return;
        }
        if (document.querySelector("[data-overlay-open]")) {
            return;
        }
        if (
            (termDialog && termDialog.open)
            || (lightbox && lightbox.open)
            || flagModalOpen()
            || (window.FlagFactModal && window.FlagFactModal.isOpen())
        ) {
            return;
        }
        if (isPreviousViewOpen(prevDialog)) {
            closePreviousDialog();
            return;
        }
        if (document.querySelector("dialog[open]")) {
            return;
        }
        var modePicker = document.getElementById("game-mode-picker");
        if (modePicker && modePicker.open) {
            return;
        }
        openStandalonePrevious();
    });
    window.addEventListener("blur", function () { ctrlAlone = false; });

    // Keyboard shortcuts (matching game_play.html KEYS mapping, dialog precedence, and mash guard)
    document.addEventListener("keydown", function (event) {
        var focusDlg = document.getElementById("mg-focus-dialog");
        var infoDlg = document.getElementById("mg-info-dialog");

        if (event.key === "Escape") {
            if (flagModalOpen()) {
                event.preventDefault();
                window.FlagRoiModal.close();
                return;
            }
            if (window.FlagFactModal && window.FlagFactModal.isOpen()) {
                event.preventDefault();
                window.FlagFactModal.close();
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
            if (isPreviousViewOpen(prevDialog)) {
                event.preventDefault();
                if (!closeOpenLightPanel()) {
                    closePreviousDialog();
                }
                return;
            }
            if (window.GameProgressPopover && typeof window.GameProgressPopover.isOpen === "function" && window.GameProgressPopover.isOpen()) {
                event.preventDefault();
                window.GameProgressPopover.close();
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
            if (!isTyping(event.target) && !document.querySelector("dialog[open], [data-overlay-open]")) {
                if (window.GameExitModal && typeof window.GameExitModal.open === "function") {
                    event.preventDefault();
                    window.GameExitModal.open({
                        onConfetti: function () {
                            if (window.GameConfetti) {
                                window.GameConfetti.burst();
                            }
                        },
                    });
                } else {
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
            }
            return;
        }

        if (event.ctrlKey || event.metaKey || event.altKey || event.defaultPrevented) {
            return;
        }
        var modePicker = document.getElementById("game-mode-picker");
        if (modePicker && modePicker.open) {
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
            if (isKey("left", key)) {
                event.preventDefault();
                stepLightbox(-1);
            } else if (isKey("right", key)) {
                event.preventDefault();
                stepLightbox(1);
            } else if (isKey("photo", key)) {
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
            (window.FlagFactModal && window.FlagFactModal.isOpen())
            || (focusDlg && focusDlg.open)
            || (infoDlg && infoDlg.open)
            || flagModalOpen()
            || document.querySelector("dialog[open], [data-overlay-open]")
        ) {
            return;
        }
        if (isPreviousViewOpen(prevDialog)) {
            var prevBodyEl = document.getElementById("mg-previous-body") || prevDialog;
            if (isKey("back", key) || (isKey("next", key) && !isInteractive(target))) {
                event.preventDefault();
                if (!event.repeat) {
                    closePreviousDialog();
                }
            } else if (isKey("terms", key)) {
                if (readCardTerms(prevBodyEl).length > 0) {
                    event.preventDefault();
                    if (!event.repeat) {
                        openTermDialog(prevBodyEl);
                    }
                }
            } else if (isKey("photo", key)) {
                var prevZoomBtn = activeTileOrCardButtonFrom(prevBodyEl, "[data-mg='zoom-open']");
                if (prevZoomBtn) {
                    event.preventDefault();
                    if (!event.repeat) {
                        openLightbox(
                            prevZoomBtn.getAttribute("data-zoom-src"),
                            prevZoomBtn.getAttribute("data-zoom-label"),
                            prevZoomBtn.getAttribute("data-zoom-slot"),
                            prevZoomBtn.closest("[data-mg='photo-wrap'], .mg-match-frame")
                        );
                    }
                }
            } else if (isKey("light", key)) {
                var prevLightToggle = prevBodyEl.querySelector("[data-mg='light-toggle']");
                if (prevLightToggle) {
                    event.preventDefault();
                    if (!event.repeat) {
                        prevLightToggle.click();
                    }
                }
            } else if (isKey("report", key)) {
                var prevReportBtn = activeTileOrCardButtonFrom(prevBodyEl, "[data-mg-report-open]:not(:disabled)");
                if (prevReportBtn) {
                    event.preventDefault();
                    if (!event.repeat) {
                        openReportDialog(prevReportBtn);
                    }
                }
            }
            return;
        }
        if (document.querySelector("dialog[open]") || document.querySelector("[data-overlay-open]")) {
            return;
        }
        if (busy || !card) {
            return;
        }

        if (isKey("back", key)) {
            if (earlierResultHtml()) {
                event.preventDefault();
                if (!event.repeat) {
                    openStandalonePrevious();
                }
            }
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
                        zoomBtn.getAttribute("data-zoom-slot"),
                        zoomBtn.closest("[data-mg='photo-wrap'], .mg-match-frame")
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
                    if (checkboxes[idx] && !checkboxes[idx].disabled) {
                        event.preventDefault();
                        checkboxes[idx].checked = !checkboxes[idx].checked;
                        checkboxes[idx].dispatchEvent(new Event("change", { bubbles: true }));
                    }
                    return;
                }
                var revChoiceBtns = answerForm.querySelectorAll("[data-mg='review-choice']");
                if (revChoiceBtns.length) {
                    if (revChoiceBtns[idx]) {
                        event.preventDefault();
                        if (!event.repeat) {
                            selectReviewPin(answerForm, revChoiceBtns[idx].getAttribute("data-slot"));
                        }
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
                var nvBtn = answerForm.querySelector("[data-testid='mg-not-visible'], [data-testid='mg-cant-tell']");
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
                var isReviewTarget = Boolean(target && target.closest && target.closest("[data-mg='review-pin'], [data-mg='review-choice']"));
                var canSubmitHere = !isInteractive(target)
                    || (target.tagName === "INPUT" && target.type === "radio")
                    || ((isCheckboxTarget || isReviewTarget) && key === "Enter");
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
            applyFlaggedStateIn(card);
            if (card.querySelector("[data-mg='next']")) {
                prefetchNext();
            }
            if (typeof document.dispatchEvent === "function" && typeof CustomEvent === "function") {
                document.dispatchEvent(new CustomEvent("game:item-shown"));
            }
        } else if (filterForm) {
            requestNextCard();
        }
    }
})();
