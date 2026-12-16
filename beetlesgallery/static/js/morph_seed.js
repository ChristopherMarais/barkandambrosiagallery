// Curator Seed Tool frontend (templates/beetles/morph_seed.html).
// Loads one eligible beetle specimen crop at a time, lets curators drop labeled gold pins for each anatomical
// part (or mark parts Not visible), and saves them via JSON POST to morph_game_seed_save.
(function () {
    "use strict";

    var root = document.getElementById("morph-seed");
    if (!root) {
        return;
    }

    var nextUrlRaw = root.getAttribute("data-next-url") || "";
    var saveUrlRaw = root.getAttribute("data-save-url") || "";
    var loadingEl = document.getElementById("mg-seed-loading");
    var emptyEl = document.getElementById("mg-seed-empty");
    var workspaceEl = document.getElementById("mg-seed-workspace");
    var speciesEl = document.getElementById("mg-seed-species");
    var viewEl = document.getElementById("mg-seed-view");
    var countNumEl = document.getElementById("mg-seed-count-num");
    var photoWrap = document.getElementById("mg-seed-photo-wrap");
    var canvasEl = document.getElementById("mg-seed-canvas");
    var imgEl = document.getElementById("mg-seed-img");
    var overlayEl = document.getElementById("mg-seed-overlay");
    var partsListEl = document.getElementById("mg-seed-parts");
    var errorEl = document.getElementById("mg-seed-error");
    var saveBtn = document.getElementById("mg-seed-save");
    var skipBtn = document.getElementById("mg-seed-skip");
    var zoomBtn = document.getElementById("mg-seed-zoom");
    var lightToggle = document.getElementById("mg-seed-light-toggle");
    var lightPanel = document.getElementById("mg-seed-light-panel");
    var brightnessEl = document.getElementById("mg-seed-brightness");
    var contrastEl = document.getElementById("mg-seed-contrast");
    var lightReset = document.getElementById("mg-seed-light-reset");
    var lightbox = document.getElementById("mg-lightbox");
    var lightboxImg = document.getElementById("mg-lightbox-img");
    var lightboxTitle = document.getElementById("mg-lightbox-title");

    var currentItem = null;
    var partsState = []; // [{ key, region, label, x, y, not_visible }]
    var activeIndex = 0;
    var busy = false;
    var brightness = 100;
    var contrast = 100;
    var skippedIds = [];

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

    function csrfToken() {
        var inp = root.querySelector("input[name='csrfmiddlewaretoken']");
        if (inp && inp.value) {
            return inp.value;
        }
        var meta = document.querySelector("meta[name='csrf-token']");
        return meta ? meta.getAttribute("content") || "" : "";
    }

    function getCropMetrics() {
        var pad = parseFloat(photoWrap && photoWrap.getAttribute("data-crop-pad") || "0.25");
        if (!isFinite(pad) || pad < 0) {
            pad = 0.25;
        }
        var denom = 1 + 2 * pad;
        return { pad: pad, start: pad / denom, span: 1 / denom };
    }

    function cropToRoi(cx, cy) {
        var m = getCropMetrics();
        var rx = Math.max(-0.08, Math.min(1.08, (cx - m.start) / m.span));
        var ry = Math.max(-0.08, Math.min(1.08, (cy - m.start) / m.span));
        return { x: rx, y: ry };
    }

    function roiToCrop(rx, ry) {
        var m = getCropMetrics();
        return { cx: m.start + rx * m.span, cy: m.start + ry * m.span };
    }

    function formatCount(n) {
        if (typeof window.digitGroupsText === "function") {
            return window.digitGroupsText(n);
        }
        return String(n);
    }

    function showError(msg) {
        if (!errorEl) return;
        errorEl.textContent = msg || "";
        errorEl.hidden = !msg;
    }

    function applyFilter() {
        if (brightness === 100 && contrast === 100) {
            root.style.removeProperty("--mg-photo-filter");
        } else {
            root.style.setProperty("--mg-photo-filter", "brightness(" + brightness + "%) contrast(" + contrast + "%)");
        }
        if (lightToggle) {
            lightToggle.classList.toggle("is-on", brightness !== 100 || contrast !== 100);
        }
    }

    function resetFilter() {
        brightness = 100;
        contrast = 100;
        if (brightnessEl) brightnessEl.value = "100";
        if (contrastEl) contrastEl.value = "100";
        applyFilter();
    }

    function normalizeParts(rawParts) {
        if (!Array.isArray(rawParts)) {
            return [];
        }
        return rawParts.map(function (p) {
            if (typeof p === "string") {
                return { key: p.toLowerCase(), region: "", label: p, x: null, y: null, not_visible: false, traitCount: 0 };
            }
            var key = p.body_part || p.key || p.part || (p.label || "").toLowerCase();
            var label = p.label || p.name || p.body_part || key;
            var src = (p.existing && typeof p.existing === "object") ? p.existing : p;
            var xVal = (src.x !== undefined && src.x !== null && src.x !== "") ? Number(src.x) : null;
            var yVal = (src.y !== undefined && src.y !== null && src.y !== "") ? Number(src.y) : null;
            var traits = Array.isArray(p.traits) ? p.traits : [];
            return {
                key: String(key),
                region: String(p.body_region || p.region || ""),
                label: String(label),
                x: isFinite(xVal) && xVal !== null ? xVal : null,
                y: isFinite(yVal) && yVal !== null ? yVal : null,
                not_visible: Boolean(src.not_visible),
                traitCount: traits.length,
            };
        });
    }

    function renderPinsOverlay() {
        if (!overlayEl) return;
        overlayEl.textContent = "";
        partsState.forEach(function (part, idx) {
            if (part.not_visible || part.x === null || part.y === null) {
                return;
            }
            var pos = roiToCrop(part.x, part.y);
            var btn = document.createElement("button");
            btn.type = "button";
            btn.className = "mg-seed-pin" + (idx === activeIndex ? " is-active" : "");
            btn.style.left = (pos.cx * 100).toFixed(3) + "%";
            btn.style.top = (pos.cy * 100).toFixed(3) + "%";
            btn.setAttribute("aria-label", part.label + " pin");

            var dot = document.createElement("span");
            dot.className = "mg-seed-pin-dot";
            dot.setAttribute("aria-hidden", "true");
            var lbl = document.createElement("span");
            lbl.className = "mg-seed-pin-label";
            lbl.textContent = part.label;
            btn.appendChild(dot);
            btn.appendChild(lbl);

            btn.addEventListener("click", function (ev) {
                ev.stopPropagation();
                activeIndex = idx;
                renderPartsList();
                renderPinsOverlay();
            });
            overlayEl.appendChild(btn);
        });
    }

    function renderPartsList() {
        if (!partsListEl) return;
        partsListEl.textContent = "";
        partsState.forEach(function (part, idx) {
            var li = document.createElement("li");
            var isPinned = !part.not_visible && part.x !== null && part.y !== null;
            li.className = "mg-seed-part"
                + (idx === activeIndex ? " is-active" : "")
                + (isPinned ? " is-pinned" : "")
                + (part.not_visible ? " is-absent" : "");

            var selectBtn = document.createElement("button");
            selectBtn.type = "button";
            selectBtn.className = "mg-seed-part-select";
            var nameSpan = document.createElement("span");
            nameSpan.textContent = part.traitCount
                ? part.label + " (" + part.traitCount + ")"
                : part.label;
            var statusSpan = document.createElement("span");
            statusSpan.className = "mg-seed-part-status";
            statusSpan.textContent = part.not_visible
                ? "Not visible"
                : isPinned
                    ? "Pinned"
                    : (idx === activeIndex ? "Click photo" : "Unpinned");
            selectBtn.appendChild(nameSpan);
            selectBtn.appendChild(statusSpan);
            selectBtn.addEventListener("click", function () {
                activeIndex = idx;
                renderPartsList();
                renderPinsOverlay();
            });
            li.appendChild(selectBtn);

            var nvBtn = document.createElement("button");
            nvBtn.type = "button";
            nvBtn.className = "mg-seed-part-btn hit-area" + (part.not_visible ? " is-on" : "");
            nvBtn.title = "Mark " + part.label + " as not visible";
            nvBtn.textContent = "Not visible";
            nvBtn.addEventListener("click", function () {
                part.not_visible = !part.not_visible;
                if (part.not_visible) {
                    part.x = null;
                    part.y = null;
                    advanceToNextUnpinned(idx);
                } else {
                    activeIndex = idx;
                }
                renderPartsList();
                renderPinsOverlay();
            });
            li.appendChild(nvBtn);

            if (isPinned) {
                var clearBtn = document.createElement("button");
                clearBtn.type = "button";
                clearBtn.className = "mg-seed-part-btn hit-area";
                clearBtn.setAttribute("aria-label", "Clear " + part.label + " pin");
                clearBtn.title = "Clear pin";
                var ic = document.createElement("i");
                ic.className = "fi fi-rr-cross-small";
                ic.setAttribute("aria-hidden", "true");
                clearBtn.appendChild(ic);
                clearBtn.addEventListener("click", function () {
                    part.x = null;
                    part.y = null;
                    activeIndex = idx;
                    renderPartsList();
                    renderPinsOverlay();
                });
                li.appendChild(clearBtn);
            }

            partsListEl.appendChild(li);
        });
    }

    function advanceToNextUnpinned(fromIdx) {
        var total = partsState.length;
        for (var step = 1; step <= total; step++) {
            var next = (fromIdx + step) % total;
            var candidate = partsState[next];
            if (!candidate.not_visible && candidate.x === null) {
                activeIndex = next;
                return;
            }
        }
    }

    function renderItem(data) {
        var item = data && (data.item !== undefined ? data.item : data);
        var countVal = (data && data.seeded_count !== undefined) ? data.seeded_count
            : (data && data.seeded_photos !== undefined) ? data.seeded_photos
            : (item && item.seeded_photos !== undefined) ? item.seeded_photos
            : (item && item.seeded_count !== undefined) ? item.seeded_count
            : undefined;
        if (countVal !== undefined && countNumEl) {
            countNumEl.textContent = formatCount(countVal);
        }
        var hasPhoto = item && (item.beetle_id || item.photo || item.crop_large || item.crop_small || item.large || item.small);
        if (!hasPhoto) {
            currentItem = null;
            if (loadingEl) loadingEl.hidden = true;
            if (workspaceEl) workspaceEl.hidden = true;
            if (emptyEl) emptyEl.hidden = false;
            if (speciesEl) speciesEl.textContent = "";
            if (viewEl) viewEl.hidden = true;
            return;
        }

        currentItem = item;
        resetFilter();
        showError("");

        if (speciesEl) {
            speciesEl.textContent = "";
            var spName = item.species_name || item.name || "";
            if (spName) {
                var em = document.createElement("i");
                em.textContent = spName;
                speciesEl.appendChild(em);
            }
        }
        var viewText = item.view || item.aspect || (item.photo && (item.photo.view || item.photo.aspect)) || "";
        if (viewEl) {
            viewEl.textContent = viewText;
            viewEl.hidden = !viewText;
        }

        var largeSrc = safeSameOriginUrl(item.crop_large || item.large || (item.photo && (item.photo.large || item.photo.crop_large)) || item.crop_small || item.small || (item.photo && (item.photo.small || item.photo.crop_small)));
        var smallSrc = safeSameOriginUrl(item.crop_small || item.small || (item.photo && (item.photo.small || item.photo.crop_small)) || largeSrc);
        if (imgEl && smallSrc) {
            imgEl.src = smallSrc;
            if (largeSrc && largeSrc !== smallSrc) {
                var hi = new Image();
                hi.decoding = "async";
                hi.onload = function () {
                    if (currentItem === item && imgEl.isConnected) {
                        imgEl.src = largeSrc;
                    }
                };
                hi.src = largeSrc;
            }
        }

        partsState = normalizeParts(item.parts || item.landmarks || []);
        activeIndex = 0;
        for (var i = 0; i < partsState.length; i++) {
            if (!partsState[i].not_visible && partsState[i].x === null) {
                activeIndex = i;
                break;
            }
        }

        renderPartsList();
        renderPinsOverlay();

        if (loadingEl) loadingEl.hidden = true;
        if (emptyEl) emptyEl.hidden = true;
        if (workspaceEl) workspaceEl.hidden = false;
    }

    function setBusy(state) {
        busy = state;
        if (saveBtn) saveBtn.disabled = state;
        if (skipBtn) skipBtn.disabled = state;
        if (window.setTabLoading) window.setTabLoading(state);
    }

    function loadNextPhoto(skipCurrent) {
        var url = safeSameOriginUrl(nextUrlRaw);
        if (!url || busy) {
            return;
        }
        if (skipCurrent && currentItem && currentItem.beetle_id) {
            skippedIds.push(currentItem.beetle_id);
        }
        setBusy(true);
        showError("");
        var query = skippedIds.length ? "?skip=" + encodeURIComponent(skippedIds.slice(-20).join(",")) : "";
        fetch(url + query, {
            method: "GET",
            credentials: "same-origin",
            headers: { "X-Requested-With": "XMLHttpRequest" },
        }).then(function (res) {
            return res.json().then(function (body) { return { ok: res.ok, body: body }; });
        }).then(function (res) {
            if (!res.ok) {
                showError((res.body && res.body.error) || "Could not load the next photo.");
                return;
            }
            renderItem(res.body);
        }).catch(function () {
            showError("Could not reach the server. Please try again.");
        }).then(function () {
            setBusy(false);
        });
    }

    function saveAndNext() {
        var url = safeSameOriginUrl(saveUrlRaw);
        if (!url || !currentItem || busy) {
            return;
        }
        var annotations = [];
        partsState.forEach(function (part) {
            if (part.not_visible) {
                annotations.push({
                    body_part: part.key,
                    body_region: part.region,
                    not_visible: true,
                    x: null,
                    y: null,
                });
            } else if (part.x !== null && part.y !== null) {
                annotations.push({
                    body_part: part.key,
                    body_region: part.region,
                    not_visible: false,
                    x: Number(part.x.toFixed(5)),
                    y: Number(part.y.toFixed(5)),
                });
            }
        });
        if (!annotations.length) {
            showError("Place at least one pin or mark a part as Not visible before saving, or click Skip photo.");
            return;
        }

        setBusy(true);
        showError("");
        var chainingNext = false;
        fetch(url, {
            method: "POST",
            credentials: "same-origin",
            headers: {
                "Content-Type": "application/json",
                "X-CSRFToken": csrfToken(),
                "X-Requested-With": "XMLHttpRequest",
            },
            body: JSON.stringify({
                beetle_id: currentItem.beetle_id,
                subject: currentItem.subject || "",
                pins: annotations,
            }),
        }).then(function (res) {
            return res.json().then(function (body) { return { ok: res.ok, body: body }; });
        }).then(function (res) {
            if (!res.ok) {
                showError((res.body && res.body.error) || "Could not save seed pins.");
                return;
            }
            if (res.body && (res.body.next !== undefined || res.body.item !== undefined || res.body.beetle_id !== undefined)) {
                renderItem(res.body.next !== undefined ? res.body.next : res.body);
            } else {
                if (res.body && res.body.seeded_count !== undefined && countNumEl) {
                    countNumEl.textContent = formatCount(res.body.seeded_count);
                }
                chainingNext = true;
                setBusy(false);
                loadNextPhoto(false);
            }
        }).catch(function () {
            showError("Could not reach the server. Please try again.");
        }).then(function () {
            if (!chainingNext) {
                setBusy(false);
            }
        });
    }

    if (canvasEl) {
        canvasEl.addEventListener("click", function (event) {
            if (!currentItem || !partsState.length || event.target.closest("button")) {
                return;
            }
            var rect = canvasEl.getBoundingClientRect();
            if (!rect.width || !rect.height) {
                return;
            }
            var cx = (event.clientX - rect.left) / rect.width;
            var cy = (event.clientY - rect.top) / rect.height;
            var roi = cropToRoi(cx, cy);
            var activePart = partsState[activeIndex];
            if (!activePart) {
                return;
            }
            activePart.x = roi.x;
            activePart.y = roi.y;
            activePart.not_visible = false;
            showError("");
            advanceToNextUnpinned(activeIndex);
            renderPartsList();
            renderPinsOverlay();
        });
    }

    if (saveBtn) {
        saveBtn.addEventListener("click", saveAndNext);
    }
    if (skipBtn) {
        skipBtn.addEventListener("click", function () {
            loadNextPhoto(true);
        });
    }

    // Lighting controls
    if (lightToggle && lightPanel) {
        lightToggle.addEventListener("click", function () {
            lightPanel.hidden = !lightPanel.hidden;
            lightToggle.setAttribute("aria-expanded", String(!lightPanel.hidden));
        });
    }
    if (brightnessEl) {
        brightnessEl.addEventListener("input", function () {
            brightness = parseInt(brightnessEl.value, 10) || 100;
            applyFilter();
        });
    }
    if (contrastEl) {
        contrastEl.addEventListener("input", function () {
            contrast = parseInt(contrastEl.value, 10) || 100;
            applyFilter();
        });
    }
    if (lightReset) {
        lightReset.addEventListener("click", resetFilter);
    }

    // Lightbox inspection
    function closeLightbox() {
        if (!lightbox) return;
        if (typeof lightbox.close === "function" && lightbox.open) lightbox.close();
        else lightbox.removeAttribute("open");
    }
    if (zoomBtn && lightbox && lightboxImg) {
        zoomBtn.addEventListener("click", function () {
            if (!imgEl || !imgEl.src) return;
            var safe = safeSameOriginUrl(imgEl.src);
            if (!safe) return;
            lightboxImg.classList.remove("is-zoomed");
            lightboxImg.src = safe;
            if (lightboxTitle && currentItem) {
                lightboxTitle.textContent = currentItem.species_name || "Inspect specimen";
            }
            if (typeof lightbox.showModal === "function") lightbox.showModal();
            else lightbox.setAttribute("open", "");
        });
    }
    if (lightbox) {
        var lbClose = document.getElementById("mg-lightbox-close");
        var lbCloseBtn = document.getElementById("mg-lightbox-close-btn");
        if (lbClose) lbClose.addEventListener("click", closeLightbox);
        if (lbCloseBtn) lbCloseBtn.addEventListener("click", closeLightbox);
        lightbox.addEventListener("click", function (ev) {
            if (ev.target === lightbox) closeLightbox();
        });
        if (lightboxImg) {
            lightboxImg.addEventListener("click", function () {
                lightboxImg.classList.toggle("is-zoomed");
            });
        }
    }

    // Keyboard shortcuts for fast curatorial seeding
    document.addEventListener("keydown", function (event) {
        var infoDlg = document.getElementById("mg-seed-info-dialog");
        if ((lightbox && lightbox.open) || (infoDlg && infoDlg.open) || !currentItem || busy) {
            return;
        }
        var tag = event.target && event.target.tagName;
        if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
            return;
        }
        if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
            event.preventDefault();
            saveAndNext();
            return;
        }
        if (event.ctrlKey || event.metaKey || event.altKey) {
            return;
        }
        if (/^[1-9]$/.test(event.key)) {
            var idx = parseInt(event.key, 10) - 1;
            if (partsState[idx]) {
                event.preventDefault();
                activeIndex = idx;
                renderPartsList();
                renderPinsOverlay();
            }
        } else if (event.key.toLowerCase() === "n") {
            var activePart = partsState[activeIndex];
            if (activePart) {
                event.preventDefault();
                activePart.not_visible = !activePart.not_visible;
                if (activePart.not_visible) {
                    activePart.x = null;
                    activePart.y = null;
                    advanceToNextUnpinned(activeIndex);
                }
                renderPartsList();
                renderPinsOverlay();
            }
        }
    });

    // Load initial photo
    loadNextPhoto(false);
})();
