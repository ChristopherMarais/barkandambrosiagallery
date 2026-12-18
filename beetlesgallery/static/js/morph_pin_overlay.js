// Shared Morphology Map pin positioning and zoom-aware spatial community-pin clustering.
// Used by both standalone Morphology (morph_game.js) and Mixed mode (game_play.html), and
// exported for Node unit testing via module.exports when available.
(function (root) {
    "use strict";

    var DEFAULT_PAD = 0.25;
    var DEFAULT_CLUSTER_PX = 26;
    var DEFAULT_BASE_RADIUS = 0.055;
    var MIN_CLUSTER_RADIUS = 0.004;
    var CONSOLIDATE_FACTOR = 0.85;
    var CONSOLIDATE_MAX_PASSES = 6;

    function getCropPad(wrap) {
        if (!wrap || typeof wrap.getAttribute !== "function") {
            return DEFAULT_PAD;
        }
        var pad = parseFloat(wrap.getAttribute("data-crop-pad") || String(DEFAULT_PAD));
        return isFinite(pad) && pad >= 0 ? pad : DEFAULT_PAD;
    }

    function getCropMetrics(wrapOrPad) {
        var pad = typeof wrapOrPad === "number"
            ? (isFinite(wrapOrPad) && wrapOrPad >= 0 ? wrapOrPad : DEFAULT_PAD)
            : getCropPad(wrapOrPad);
        var denom = 1 + 2 * pad;
        return {
            pad: pad,
            start: pad / denom,
            span: 1 / denom,
        };
    }

    function cropToRoi(cx, cy, wrapOrPad) {
        var m = getCropMetrics(wrapOrPad);
        var rx = (cx - m.start) / m.span;
        var ry = (cy - m.start) / m.span;
        // Clamp to match server morph_game_rules.in_roi_bounds (-0.05..1.05)
        rx = Math.max(-0.05, Math.min(1.05, rx));
        ry = Math.max(-0.05, Math.min(1.05, ry));
        return { x: rx, y: ry };
    }

    function roiToCrop(rx, ry, wrapOrPad) {
        var m = getCropMetrics(wrapOrPad);
        return {
            cx: m.start + rx * m.span,
            cy: m.start + ry * m.span,
            span: m.span,
        };
    }

    function formatCount(n) {
        var val = Math.max(0, Math.round(Number(n) || 0));
        if (root && typeof root.digitGroupsText === "function") {
            return root.digitGroupsText(val);
        }
        return String(val);
    }

    function clusterTier(n) {
        if (n >= 50) {
            return "lg";
        }
        if (n >= 10) {
            return "md";
        }
        return "sm";
    }

    // Deterministic weighted greedy clustering in normalized crop coordinates, scaled by zoom.
    // Input points: [{x, y, n}, ...] in ROI coordinates (or {cx, cy, n} when opts.inCropSpace is true).
    function clusterCommunityPins(points, zoom, opts) {
        if (!Array.isArray(points) || !points.length) {
            return [];
        }
        opts = opts || {};
        var scale = Math.max(1, Number(zoom) || 1);
        var inCropSpace = Boolean(opts.inCropSpace);
        var metrics = getCropMetrics(typeof opts.pad === "number" ? opts.pad : DEFAULT_PAD);
        var width = Number(opts.width) || 0;
        var height = Number(opts.height) || 0;
        var clusterPx = Number(opts.clusterPx) > 0 ? Number(opts.clusterPx) : DEFAULT_CLUSTER_PX;
        var baseRadius = Number(opts.baseRadius) > 0 ? Number(opts.baseRadius) : DEFAULT_BASE_RADIUS;
        var minRadius = Number(opts.minRadius) > 0 ? Number(opts.minRadius) : MIN_CLUSTER_RADIUS;

        var rx;
        var ry;
        if (width > 0 && height > 0) {
            rx = Math.max(minRadius, clusterPx / (width * scale));
            ry = Math.max(minRadius, clusterPx / (height * scale));
        } else {
            var r = Math.max(minRadius, baseRadius / scale);
            rx = r;
            ry = r;
        }

        var items = [];
        for (var i = 0; i < points.length; i += 1) {
            var pt = points[i];
            if (!pt || typeof pt !== "object") {
                continue;
            }
            var n = pt.n === undefined ? 1 : Number(pt.n);
            if (!isFinite(n) || n < 1) {
                continue;
            }
            var cx;
            var cy;
            if (inCropSpace) {
                cx = Number(pt.cx);
                cy = Number(pt.cy);
            } else {
                var px = Number(pt.x);
                var py = Number(pt.y);
                if (!isFinite(px) || !isFinite(py)) {
                    continue;
                }
                cx = metrics.start + px * metrics.span;
                cy = metrics.start + py * metrics.span;
            }
            if (!isFinite(cx) || !isFinite(cy)) {
                continue;
            }
            items.push({ cx: cx, cy: cy, n: Math.round(n) });
        }

        if (!items.length) {
            return [];
        }

        // Deterministic sort: heaviest anchor points first, then spatial order
        items.sort(function (a, b) {
            if (b.n !== a.n) return b.n - a.n;
            if (a.cx !== b.cx) return a.cx - b.cx;
            return a.cy - b.cy;
        });

        var clusters = [];
        for (var j = 0; j < items.length; j += 1) {
            var item = items[j];
            var bestIdx = -1;
            var bestDist = Infinity;
            for (var k = 0; k < clusters.length; k += 1) {
                var c = clusters[k];
                var d = Math.hypot((item.cx - c.cx) / rx, (item.cy - c.cy) / ry);
                if (d <= 1 && d < bestDist) {
                    bestDist = d;
                    bestIdx = k;
                }
            }
            if (bestIdx !== -1) {
                var target = clusters[bestIdx];
                target.sumX += item.cx * item.n;
                target.sumY += item.cy * item.n;
                target.n += item.n;
                target.cx = target.sumX / target.n;
                target.cy = target.sumY / target.n;
            } else {
                clusters.push({
                    cx: item.cx,
                    cy: item.cy,
                    sumX: item.cx * item.n,
                    sumY: item.cy * item.n,
                    n: item.n,
                });
            }
        }

        // Consolidate any neighboring clusters whose centroids drifted within badge overlap distance
        for (var pass = 0; pass < CONSOLIDATE_MAX_PASSES && clusters.length > 1; pass += 1) {
            var mergedAny = false;
            for (var aIdx = 0; aIdx < clusters.length; aIdx += 1) {
                var ca = clusters[aIdx];
                if (!ca) {
                    continue;
                }
                for (var bIdx = aIdx + 1; bIdx < clusters.length; bIdx += 1) {
                    var cb = clusters[bIdx];
                    if (!cb) {
                        continue;
                    }
                    var pairDist = Math.hypot((ca.cx - cb.cx) / rx, (ca.cy - cb.cy) / ry);
                    if (pairDist <= CONSOLIDATE_FACTOR) {
                        ca.sumX += cb.sumX;
                        ca.sumY += cb.sumY;
                        ca.n += cb.n;
                        ca.cx = ca.sumX / ca.n;
                        ca.cy = ca.sumY / ca.n;
                        clusters[bIdx] = null;
                        mergedAny = true;
                    }
                }
            }
            if (!mergedAny) {
                break;
            }
            clusters = clusters.filter(Boolean);
        }

        var out = clusters.map(function (c) {
            return { cx: c.cx, cy: c.cy, n: c.n };
        });
        // Draw single dots below larger cluster badges in deterministic spatial order
        out.sort(function (a, b) {
            if (a.n !== b.n) return a.n - b.n;
            if (a.cx !== b.cx) return a.cx - b.cx;
            return a.cy - b.cy;
        });
        return out;
    }

    function readCommunityPins(scope) {
        if (!scope || typeof scope.querySelector !== "function") {
            return [];
        }
        var raw = "";
        var scriptEl = scope.querySelector("[data-mg-community-pins-json] script")
            || scope.querySelector("#mg-community-pins");
        if (scriptEl && scriptEl.textContent) {
            raw = scriptEl.textContent;
        } else {
            var layer = scope.querySelector("[data-mg-layer='community-pins']");
            if (layer) {
                raw = layer.getAttribute("data-community-pins") || "";
            }
        }
        if (!raw) {
            return [];
        }
        try {
            var parsed = JSON.parse(raw);
            return Array.isArray(parsed) ? parsed : [];
        } catch (err) {
            return [];
        }
    }

    function measureCanvas(canvas, img) {
        var w = canvas && canvas.offsetWidth ? canvas.offsetWidth : (img && img.clientWidth ? img.clientWidth : 0);
        var h = canvas && canvas.offsetHeight ? canvas.offsetHeight : (img && img.clientHeight ? img.clientHeight : 0);
        return { width: w, height: h };
    }

    function renderCommunityPins(wrap, zoom, opts) {
        opts = opts || {};
        var layer = opts.layer || (wrap && wrap.querySelector ? wrap.querySelector("[data-mg-layer='community-pins']") : null);
        if (!layer) {
            return 0;
        }
        var pins = Array.isArray(opts.pins) ? opts.pins : readCommunityPins(wrap);
        if (!pins.length) {
            layer.textContent = "";
            layer.hidden = true;
            return 0;
        }
        var canvas = opts.canvas || (wrap && wrap.querySelector ? wrap.querySelector("[data-mg='photo-canvas']") : null);
        var img = opts.img || (canvas && canvas.querySelector ? canvas.querySelector("img") : null);
        var dims = measureCanvas(canvas, img);
        var pad = getCropPad(wrap);
        var clusters = clusterCommunityPins(pins, zoom || 1, {
            pad: pad,
            width: dims.width,
            height: dims.height,
        });

        layer.textContent = "";
        if (!clusters.length) {
            layer.hidden = true;
            return 0;
        }

        var doc = layer.ownerDocument || document;
        var frag = doc.createDocumentFragment();
        for (var i = 0; i < clusters.length; i += 1) {
            var c = clusters[i];
            var marker = doc.createElement("span");
            marker.style.left = (c.cx * 100).toFixed(3) + "%";
            marker.style.top = (c.cy * 100).toFixed(3) + "%";
            marker.setAttribute("data-community-count", String(c.n));
            marker.setAttribute("role", "img");
            if (c.n === 1) {
                marker.className = "mg-community-pin mg-community-dot";
                var singleLabel = "1 other player pinned here";
                marker.setAttribute("title", singleLabel);
                marker.setAttribute("aria-label", singleLabel);
            } else {
                var formatted = formatCount(c.n);
                marker.className = "mg-community-pin mg-community-cluster mg-community-cluster--" + clusterTier(c.n);
                marker.textContent = formatted;
                var multiLabel = formatted + " other players pinned here";
                marker.setAttribute("title", multiLabel);
                marker.setAttribute("aria-label", multiLabel);
            }
            frag.appendChild(marker);
        }
        layer.appendChild(frag);
        layer.hidden = false;
        return clusters.length;
    }

    function positionElement(el, wrap) {
        var rx = parseFloat(el.getAttribute("data-roi-x"));
        var ry = parseFloat(el.getAttribute("data-roi-y"));
        if (!isFinite(rx) || !isFinite(ry)) {
            return;
        }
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
    }

    function positionOverlayPins(container) {
        if (!container || typeof container.querySelectorAll !== "function") {
            return;
        }
        container.querySelectorAll("[data-roi-x][data-roi-y]").forEach(function (el) {
            var wrap = el.closest ? el.closest("[data-mg='photo-wrap']") : null;
            positionElement(el, wrap);
        });

        var wraps = [];
        if (container.matches && container.matches("[data-mg='photo-wrap']")) {
            wraps.push(container);
        }
        container.querySelectorAll("[data-mg='photo-wrap']").forEach(function (w) {
            if (wraps.indexOf(w) === -1) {
                wraps.push(w);
            }
        });
        wraps.forEach(function (wrap) {
            var layer = wrap.querySelector("[data-mg-layer='community-pins']");
            if (!layer) {
                return;
            }
            renderCommunityPins(wrap, 1);
            var canvas = wrap.querySelector("[data-mg='photo-canvas']");
            var img = wrap.querySelector("[data-mg='photo-img']");
            var needsMeasure = !(canvas && canvas.offsetWidth);
            if (needsMeasure && typeof requestAnimationFrame === "function") {
                requestAnimationFrame(function () {
                    if (!wrap.isConnected) {
                        return;
                    }
                    var vp = wrap.querySelector(".mg-photo-viewport");
                    var curZoom = vp && vp._mgZoom && typeof vp._mgZoom.scale === "function" ? vp._mgZoom.scale() : 1;
                    renderCommunityPins(wrap, curZoom);
                });
            }
            if (img && (!img.complete || needsMeasure)) {
                img.addEventListener("load", function () {
                    if (!wrap.isConnected) {
                        return;
                    }
                    var vp = wrap.querySelector(".mg-photo-viewport");
                    var curZoom = vp && vp._mgZoom && typeof vp._mgZoom.scale === "function" ? vp._mgZoom.scale() : 1;
                    renderCommunityPins(wrap, curZoom);
                }, { once: true });
            }
        });
    }

    function clearLightboxOverlay(lightboxOverlay) {
        if (!lightboxOverlay) {
            return;
        }
        lightboxOverlay.textContent = "";
        lightboxOverlay.hidden = true;
    }

    function syncLightboxOverlay(sourceWrap, lightboxCanvas, lightboxOverlay, zoom) {
        if (!lightboxOverlay) {
            return false;
        }
        clearLightboxOverlay(lightboxOverlay);
        if (!sourceWrap || !lightboxCanvas) {
            return false;
        }
        var pins = readCommunityPins(sourceWrap);
        var resultMarkers = sourceWrap.querySelectorAll("[data-mg='result-ring'], [data-mg='result-pin']");
        var reviewPins = sourceWrap.querySelectorAll("[data-mg='review-pin']");
        if (!pins.length && !resultMarkers.length && !reviewPins.length) {
            return false;
        }

        var doc = lightboxOverlay.ownerDocument || document;
        var maskLayer = doc.createElement("div");
        maskLayer.className = "mg-overlay-layer mg-overlay-layer--mask";
        maskLayer.setAttribute("data-mg-layer", "validated-mask");
        maskLayer.hidden = true;
        lightboxOverlay.appendChild(maskLayer);

        var heatLayer = doc.createElement("div");
        heatLayer.className = "mg-overlay-layer mg-overlay-layer--heatmap";
        heatLayer.setAttribute("data-mg-layer", "xai-heatmap");
        heatLayer.hidden = true;
        lightboxOverlay.appendChild(heatLayer);

        var communityLayer = doc.createElement("div");
        communityLayer.className = "mg-overlay-layer mg-overlay-layer--community";
        communityLayer.setAttribute("data-mg-layer", "community-pins");
        communityLayer.hidden = true;
        lightboxOverlay.appendChild(communityLayer);

        if (pins.length) {
            renderCommunityPins(sourceWrap, zoom || 1, {
                layer: communityLayer,
                canvas: lightboxCanvas,
                pins: pins,
            });
        }

        resultMarkers.forEach(function (srcMarker) {
            var clone = srcMarker.cloneNode(true);
            positionElement(clone, sourceWrap);
            lightboxOverlay.appendChild(clone);
        });

        reviewPins.forEach(function (srcPin) {
            var marker = doc.createElement("span");
            marker.className = (srcPin.className || "mg-review-pin") + " mg-review-pin--result";
            marker.setAttribute("data-roi-x", srcPin.getAttribute("data-roi-x") || "");
            marker.setAttribute("data-roi-y", srcPin.getAttribute("data-roi-y") || "");
            marker.setAttribute("aria-hidden", "true");
            marker.textContent = srcPin.textContent || "";
            positionElement(marker, sourceWrap);
            lightboxOverlay.appendChild(marker);
        });

        lightboxOverlay.hidden = false;
        return true;
    }

    function updateLightboxCommunityPins(sourceWrap, lightboxCanvas, lightboxOverlay, zoom) {
        if (!sourceWrap || !lightboxCanvas || !lightboxOverlay || lightboxOverlay.hidden) {
            return 0;
        }
        var communityLayer = lightboxOverlay.querySelector("[data-mg-layer='community-pins']");
        if (!communityLayer) {
            return 0;
        }
        return renderCommunityPins(sourceWrap, zoom || 1, {
            layer: communityLayer,
            canvas: lightboxCanvas,
        });
    }

    var api = {
        DEFAULT_PAD: DEFAULT_PAD,
        DEFAULT_CLUSTER_PX: DEFAULT_CLUSTER_PX,
        DEFAULT_BASE_RADIUS: DEFAULT_BASE_RADIUS,
        getCropMetrics: getCropMetrics,
        cropToRoi: cropToRoi,
        roiToCrop: roiToCrop,
        clusterCommunityPins: clusterCommunityPins,
        readCommunityPins: readCommunityPins,
        renderCommunityPins: renderCommunityPins,
        positionOverlayPins: positionOverlayPins,
        syncLightboxOverlay: syncLightboxOverlay,
        updateLightboxCommunityPins: updateLightboxCommunityPins,
        clearLightboxOverlay: clearLightboxOverlay,
    };

    if (typeof module !== "undefined" && module.exports) {
        module.exports = api;
    }
    if (root) {
        root.MorphPinOverlay = api;
    }
})(typeof window !== "undefined" ? window : (typeof globalThis !== "undefined" ? globalThis : null));
