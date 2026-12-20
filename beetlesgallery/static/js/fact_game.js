// Fact Check, the reading game (templates/beetles/fact_game.html). The server keeps each statement; this only
// asks for the next one, posts the answer, and shows the card that comes back. A card is HTML the server rendered.
(function () {
    "use strict";

    var KEYS = {
        up: ["ArrowUp", "w"],
        down: ["ArrowDown", "s"],
        left: ["ArrowLeft", "a"],
        right: ["ArrowRight", "d"],
        next: ["Enter", " "],
        skip: ["Delete", "End", "x"],
        back: ["Backspace", "z"],
        report: ["PageDown", "r"],
        open: ["o"],
    };

    function isKey(name, key) {
        return KEYS[name].indexOf(key) !== -1;
    }

    function syncSubmitHint(form) {
        if (!form || !form.querySelector) {
            return;
        }
        var hint = form.querySelector("[data-fg='submit-hint']");
        if (!hint) {
            return;
        }
        var style = form.getAttribute ? (form.getAttribute("data-fg-style") || "") : "";
        if (style === "recall") {
            hint.textContent = "Pick yes or no.";
        } else if (needsSourceOpen(form)) {
            hint.textContent = "Open the source, then pick one.";
        } else {
            hint.textContent = "Pick one.";
        }
        hint.classList.remove("is-hidden");
    }

    function syncOptionSelection(form) {
        if (!form || !form.querySelectorAll) {
            return;
        }
        form.querySelectorAll(".fg-option").forEach(function (label) {
            var radio = label.querySelector("input[name='pick']");
            label.classList.toggle("is-selected", Boolean(radio && radio.checked));
        });
        syncSubmitHint(form);
    }

    function selectRadio(radio) {
        if (!radio) {
            return;
        }
        radio.checked = true;
        if (radio.form) {
            syncOptionSelection(radio.form);
        }
        radio.dispatchEvent(new Event("change", { bubbles: true }));
    }

    function stepPick(form, delta) {
        var radios = form.querySelectorAll("input[name='pick']");
        if (!radios.length) {
            return;
        }
        var idx = -1;
        for (var i = 0; i < radios.length; i++) {
            if (radios[i].checked) {
                idx = i;
                break;
            }
        }
        var nextIdx = idx === -1 ? (delta > 0 ? 0 : radios.length - 1) : (idx + delta + radios.length) % radios.length;
        selectRadio(radios[nextIdx]);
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

    function readCsrf(scope) {
        var inp = scope && scope.querySelector ? scope.querySelector("input[name='csrfmiddlewaretoken']") : null;
        if (inp && inp.value) return inp.value;
        var meta = document.querySelector("meta[name='csrf-token']");
        return meta ? meta.getAttribute("content") || "" : "";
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
            return form.querySelector("[data-testid='fg-skip'], button[data-pick='skip']");
        }
        if (pickVal === "no_access") {
            return form.querySelector("[data-testid='fg-no-access'], button[data-pick='no_access']");
        }
        return form.querySelector("[data-testid='fg-answer']");
    }

    function setButtonBusy(btn, on) {
        if (!btn || btn.isConnected === false) {
            return;
        }
        var builtInSpin = btn.querySelector ? btn.querySelector("[data-fg-spin]") : null;
        var dynSpin = btn.querySelector ? btn.querySelector("[data-fg-dyn-spin]") : null;
        if (on) {
            if (btn._fgBusyCount === undefined || btn._fgBusyCount === 0) {
                btn._fgWasDisabled = Boolean(btn.disabled);
            }
            btn._fgBusyCount = (btn._fgBusyCount || 0) + 1;
            btn.setAttribute("aria-busy", "true");
            btn.disabled = true;
            if (builtInSpin) {
                builtInSpin.hidden = false;
            } else if (!dynSpin && typeof document.createElement === "function") {
                var sp = document.createElement("span");
                var isCompact = Boolean(
                    btn.getAttribute && (
                        btn.getAttribute("data-pick") === "skip"
                        || btn.getAttribute("data-testid") === "fg-skip"
                    )
                );
                sp.className = "loading-spinner " + (isCompact ? "loading-spinner-xs" : "loading-spinner-sm") + " loading-spinner-current";
                sp.setAttribute("data-fg-dyn-spin", "1");
                sp.setAttribute("aria-hidden", "true");
                if (typeof btn.insertBefore === "function") {
                    btn.insertBefore(sp, btn.firstChild);
                } else if (typeof btn.appendChild === "function") {
                    btn.appendChild(sp);
                }
            }
        } else {
            if (btn._fgBusyCount && btn._fgBusyCount > 1) {
                btn._fgBusyCount -= 1;
                return;
            }
            btn._fgBusyCount = 0;
            btn.removeAttribute("aria-busy");
            if (btn._fgWasDisabled !== undefined) {
                btn.disabled = Boolean(btn._fgWasDisabled);
                delete btn._fgWasDisabled;
            }
            if (builtInSpin) {
                builtInSpin.hidden = true;
            }
            if (dynSpin && dynSpin.parentNode) {
                dynSpin.parentNode.removeChild(dynSpin);
            } else if (dynSpin && typeof dynSpin.remove === "function") {
                dynSpin.remove();
            }
        }
    }

    var SOURCE_REMINDER = "Open the source first before choosing an answer.";

    function needsSourceOpen(form) {
        if (!form || !form.querySelector) {
            return false;
        }
        var inp = form.querySelector("input[name='source_opened'][data-fg-source-opened]");
        return Boolean(inp && inp.value !== "1");
    }

    function markSourceOpened(form) {
        if (!form || !form.querySelector) {
            return;
        }
        var inp = form.querySelector("input[name='source_opened'][data-fg-source-opened]");
        if (inp) {
            inp.value = "1";
        }
        var opts = form.querySelector(".fg-options");
        if (opts) {
            opts.removeAttribute("data-fg-source-locked");
        }
        var rem = form.querySelector("[data-fg='source-reminder']");
        if (rem) {
            rem.textContent = "";
            rem.hidden = true;
        }
        var openBtn = form.querySelector("[data-testid='fg-open']");
        if (openBtn) {
            openBtn.classList.remove("fg-open-pulse");
            openBtn.classList.add("fg-open-done");
            var openLbl = openBtn.querySelector("[data-fg-open-label]");
            if (openLbl) {
                openLbl.textContent = "Source opened";
            }
        }
        syncSubmitHint(form);
    }

    function remindOpenSource(form, onFallbackError) {
        if (!form || !form.querySelector) {
            return;
        }
        form.querySelectorAll("input[name='pick']").forEach(function (radio) {
            radio.checked = false;
        });
        syncOptionSelection(form);
        var answerBtn = form.querySelector("[data-testid='fg-answer']");
        if (answerBtn) {
            answerBtn.disabled = true;
        }
        var elseBox = form.querySelector("[data-fg='else']");
        if (elseBox) {
            elseBox.hidden = true;
        }
        var rem = form.querySelector("[data-fg='source-reminder']");
        if (rem) {
            rem.textContent = SOURCE_REMINDER;
            rem.hidden = false;
        } else if (typeof onFallbackError === "function") {
            onFallbackError(form, SOURCE_REMINDER);
        }
        var openBtn = form.querySelector("[data-testid='fg-open']");
        if (openBtn) {
            if (openBtn._fgPulseTimer) {
                clearTimeout(openBtn._fgPulseTimer);
            }
            openBtn.classList.remove("fg-open-pulse");
            void openBtn.offsetWidth;
            openBtn.classList.add("fg-open-pulse");
            openBtn._fgPulseTimer = setTimeout(function () {
                openBtn.classList.remove("fg-open-pulse");
                openBtn._fgPulseTimer = null;
            }, 1400);
            if (typeof openBtn.scrollIntoView === "function") {
                var rect = openBtn.getBoundingClientRect();
                if (rect.top < 0 || rect.bottom > window.innerHeight) {
                    openBtn.scrollIntoView({ block: "nearest", behavior: "smooth" });
                }
            }
        }
    }

    var flaggedRowIds = {};

    function applyFlaggedStateIn(container) {
        if (!container || !container.querySelectorAll) {
            return;
        }
        container.querySelectorAll("[data-flag-fact-open]").forEach(function (btn) {
            var rid = String(btn.getAttribute("data-flag-row-id") || "");
            if (rid && flaggedRowIds[rid]) {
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
        });
    }

    if (typeof document.addEventListener === "function") {
        document.addEventListener("flagfact:submitted", function (event) {
            var detail = event && event.detail ? event.detail : null;
            if (!detail || !detail.rowId) {
                return;
            }
            flaggedRowIds[String(detail.rowId)] = true;
            applyFlaggedStateIn(document.getElementById("fg-card"));
            applyFlaggedStateIn(document.getElementById("fg-reading"));
            applyFlaggedStateIn(document.getElementById("fg-previous-body"));
            applyFlaggedStateIn(document.getElementById("mixed-extra-inner"));
        });
    }

    function isPreviousViewOpen(el) {
        var target = el || document.getElementById("fg-previous-dialog");
        if (!target) {
            return false;
        }
        if (typeof target.showModal === "function") {
            return Boolean(target.open);
        }
        return !target.hidden;
    }

    function openPreviousDialogWith(html) {
        var prevDlg = document.getElementById("fg-previous-dialog");
        var prevBody = document.getElementById("fg-previous-body");
        if (!prevDlg || !prevBody || !html) {
            return false;
        }
        if (window.GameProgressPopover && typeof window.GameProgressPopover.close === "function") {
            if (typeof window.GameProgressPopover.isOpen !== "function" || window.GameProgressPopover.isOpen()) {
                window.GameProgressPopover.close();
            }
        }
        prevBody.innerHTML = html;
        prevBody.querySelectorAll("form[data-fg='next']").forEach(function (el) {
            el.remove();
        });
        var prevFoot = prevDlg.querySelector ? prevDlg.querySelector("[data-fg-previous-foot]") : null;
        var sideFooter = prevBody.querySelector(".fg-side-footer");
        if (sideFooter && typeof document.createElement === "function") {
            while (sideFooter.firstChild) {
                sideFooter.removeChild(sideFooter.firstChild);
            }
            var retBtn = document.createElement("button");
            retBtn.type = "button";
            retBtn.className = "btn-primary fg-tap fg-previous-return";
            retBtn.setAttribute("data-fg-previous-close", "1");
            retBtn.setAttribute("data-testid", "fg-previous-return");
            retBtn.textContent = "Back to game";
            sideFooter.appendChild(retBtn);
            if (prevFoot) prevFoot.hidden = true;
        } else if (prevFoot) {
            prevFoot.hidden = false;
        }
        applyFlaggedStateIn(prevBody);
        if (typeof prevDlg.showModal === "function") {
            if (!prevDlg.open) prevDlg.showModal();
        } else {
            prevDlg.hidden = false;
            prevDlg.open = true;
            prevDlg.setAttribute("data-open", "1");
        }
        if (prevBody.scrollTop > 0) {
            prevBody.scrollTop = 0;
        }
        var focusTarget = prevBody.querySelector("[data-fg-previous-close]") || document.getElementById("fg-previous-done");
        if (focusTarget && typeof focusTarget.focus === "function") {
            focusTarget.focus();
        }
        return true;
    }

    function closePreviousDialog() {
        var prevDlg = document.getElementById("fg-previous-dialog");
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

    function makeRetryButton(retryFn) {
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn-secondary fg-tap";
        btn.setAttribute("data-testid", "fg-retry");
        btn.textContent = "Retry";
        btn.addEventListener("click", function () {
            retryFn();
        });
        return btn;
    }

    function renderInlineError(box, message, retryFn) {
        if (!box) {
            return;
        }
        var text = message || "Could not reach the server. Please try again.";
        box.textContent = "";
        if (typeof document.createElement === "function" && typeof box.appendChild === "function") {
            var msg = document.createElement("span");
            msg.textContent = text;
            box.appendChild(msg);
            if (retryFn) {
                var wrap = document.createElement("div");
                wrap.className = "fg-retry-wrap";
                wrap.appendChild(makeRetryButton(retryFn));
                box.appendChild(wrap);
            }
        } else {
            box.textContent = text;
        }
        box.hidden = false;
    }

    function openExitRecap(fallbackUrl) {
        if (window.GameExitModal && typeof window.GameExitModal.open === "function") {
            window.GameExitModal.open({
                onConfetti: function () {
                    if (window.GameConfetti && typeof window.GameConfetti.burst === "function") {
                        window.GameConfetti.burst();
                    }
                },
            });
            return true;
        }
        if (fallbackUrl) {
            try {
                var u = new URL(fallbackUrl, window.location.href);
                if (u.origin === window.location.origin && (u.protocol === "http:" || u.protocol === "https:")) {
                    window.location.assign(u.href);
                    return true;
                }
            } catch (e) { /* ignore invalid URL */ }
        }
        return false;
    }

    function createEmbeddedHost(opts) {
        opts = opts || {};
        var hostEl = opts.hostEl;
        var cardEl = opts.cardEl || hostEl;
        if (!hostEl || !cardEl) {
            return null;
        }

        var MASH_MS = 400;
        var MAX_HISTORY = 2;
        var shownAt = Date.now();
        var readyAt = performance.now() + MASH_MS;
        var busy = false;
        var lastResultHtml = "";
        var history = [];
        var prevDialog = document.getElementById("fg-previous-dialog");

        if (prevDialog && !prevDialog._fgBound) {
            prevDialog._fgBound = true;
            var pClose = document.getElementById("fg-previous-close");
            var pDone = document.getElementById("fg-previous-done");
            if (pClose) pClose.addEventListener("click", closePreviousDialog);
            if (pDone) pDone.addEventListener("click", closePreviousDialog);
            prevDialog.addEventListener("click", function (ev) {
                if (ev.target === prevDialog && typeof prevDialog.showModal === "function") {
                    closePreviousDialog();
                    return;
                }
                if (ev.target && ev.target.closest && ev.target.closest("[data-fg-previous-close]")) {
                    ev.preventDefault();
                    closePreviousDialog();
                }
            });
        }

        function setSpin(form, on) {
            if (!form || !form.querySelector) return;
            var spin = form.querySelector("[data-fg-spin]");
            if (spin) spin.hidden = !on;
        }

        function getBackContext() {
            var resEl = cardEl.querySelector("[data-testid='fg-result']");
            return {
                onResult: Boolean(resEl),
                rowId: resEl ? String(resEl.getAttribute("data-fg-row-id") || "") : "",
            };
        }

        function recordLocalResult(html) {
            if (!html) return "";
            var resEl = cardEl.querySelector("[data-testid='fg-result']");
            var rowId = resEl ? String(resEl.getAttribute("data-fg-row-id") || "") : "";
            var existingIdx = -1;
            if (rowId) {
                for (var i = 0; i < history.length; i++) {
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
            return rowId;
        }

        function getLocalEarlierHtml(ctx) {
            if (ctx && ctx.onResult) {
                return history.length > 1 ? history[history.length - 2].html : "";
            }
            return history.length > 0 ? history[history.length - 1].html : lastResultHtml;
        }

        function syncBackButton() {
            var backBtns = cardEl.querySelectorAll("[data-testid='fg-back']");
            if (!backBtns.length) return;
            var ctx = getBackContext();
            var hasBack = typeof opts.canBack === "function"
                ? Boolean(opts.canBack(ctx))
                : Boolean(getLocalEarlierHtml(ctx));
            backBtns.forEach(function (backBtn) {
                backBtn.setAttribute("aria-disabled", hasBack ? "false" : "true");
                if (backBtn.classList && backBtn.classList.contains("fg-empty-back")) {
                    backBtn.hidden = !hasBack;
                }
            });
        }

        function triggerBack() {
            var ctx = getBackContext();
            if (typeof opts.onBack === "function") return Boolean(opts.onBack(ctx));
            var html = getLocalEarlierHtml(ctx);
            return html ? openPreviousDialogWith(html) : false;
        }

        function mountHtml(html) {
            cardEl.innerHTML = html || "";
            if (cardEl.querySelector("[data-testid='fg-nothing-left']")) {
                return false;
            }
            shownAt = Date.now();
            readyAt = performance.now() + MASH_MS;
            var ansForm = cardEl.querySelector("form[data-fg='answer']");
            if (ansForm) syncOptionSelection(ansForm);
            applyFlaggedStateIn(cardEl);
            syncBackButton();
            if (hostEl.scrollTop > 0) hostEl.scrollTop = 0;
            var nextBtn = cardEl.querySelector("[data-testid='fg-next']");
            if (nextBtn) nextBtn.focus();
            return true;
        }

        function triggerNext(triggerBtn) {
            if (busy) return;
            if (performance.now() < readyAt) return;
            if (typeof opts.onNext !== "function") return;
            var nextBtn = triggerBtn || cardEl.querySelector("[data-testid='fg-next']");
            busy = true;
            cardEl.setAttribute("aria-busy", "true");
            if (nextBtn) setButtonBusy(nextBtn, true);
            else setSpin(cardEl, true);
            startTabLoading();
            Promise.resolve().then(function () {
                return opts.onNext();
            }).catch(function () {
                // Host handles transition error display
            }).then(function () {
                busy = false;
                if (nextBtn) setButtonBusy(nextBtn, false);
                else setSpin(cardEl, false);
                cardEl.removeAttribute("aria-busy");
                stopTabLoading();
            });
        }

        function submitAnswerForm(form, extra, triggerBtn) {
            if (busy || !form) return;
            if (performance.now() < readyAt) return;
            var fd = new FormData(form);
            Object.keys(extra || {}).forEach(function (k) { fd.set(k, extra[k]); });
            fd.set("seconds", String(Math.max(0, Math.round((Date.now() - shownAt) / 1000))));
            var pickVal = String(fd.get("pick") || "");
            var targetUrl = form.getAttribute("action") || opts.answerUrl || "";
            if (!targetUrl) return;
            var activeBtn = resolveAnswerTrigger(form, extra || { pick: pickVal }, triggerBtn);
            busy = true;
            if (activeBtn) setButtonBusy(activeBtn, true);
            else setSpin(form, true);
            cardEl.setAttribute("aria-busy", "true");
            startTabLoading();
            function retrySubmit() {
                submitAnswerForm(form, extra, activeBtn);
            }
            fetch(targetUrl, {
                method: "POST",
                body: fd,
                credentials: "same-origin",
                headers: { "X-CSRFToken": readCsrf(form) },
            }).then(function (resp) {
                return resp.json().catch(function () { return {}; }).then(function (payload) { return { ok: resp.ok, status: resp.status || 0, payload: payload }; });
            }).then(function (res) {
                if (!res.ok) {
                    if (res.payload && res.payload.requires_source) {
                        remindOpenSource(form);
                        return;
                    }
                    var errEl = form.querySelector(".fg-error");
                    renderInlineError(
                        errEl,
                        (res.payload && res.payload.error) || "Could not submit.",
                        res.status >= 500 ? retrySubmit : null
                    );
                    return;
                }
                var payload = res.payload || {};
                var skipped = pickVal === "skip" || pickVal === "no_access";
                var rowId = "";
                if (!skipped && payload.card) {
                    mountHtml(payload.card);
                    rowId = recordLocalResult(payload.card);
                }
                if (typeof opts.onAnswered === "function") {
                    opts.onAnswered(payload, { skipped: skipped, pick: pickVal, rowId: rowId });
                }
                if (skipped) {
                    if (typeof opts.onNext === "function") {
                        return Promise.resolve(opts.onNext());
                    }
                    return;
                }
                if (payload.card) {
                    syncBackButton();
                } else if (typeof opts.onNext === "function") {
                    return Promise.resolve(opts.onNext());
                }
            }).catch(function () {
                var errEl = form.querySelector(".fg-error");
                renderInlineError(errEl, "Could not reach the server. Please try again.", retrySubmit);
            }).then(function () {
                busy = false;
                if (activeBtn) setButtonBusy(activeBtn, false);
                else setSpin(form, false);
                cardEl.removeAttribute("aria-busy");
                stopTabLoading();
            });
        }

        hostEl.addEventListener("click", function (ev) {
            if (!opts.isActive || !opts.isActive()) return;
            var openLink = ev.target.closest ? ev.target.closest("[data-testid='fg-open']") : null;
            if (openLink) {
                var openForm = openLink.closest("form[data-fg='answer']");
                if (openForm) markSourceOpened(openForm);
                return;
            }
            var optHit = ev.target.closest ? ev.target.closest(".fg-option, input[name='pick']") : null;
            if (optHit) {
                var optForm = optHit.closest("form[data-fg='answer']");
                if (optForm && needsSourceOpen(optForm)) {
                    ev.preventDefault();
                    remindOpenSource(optForm);
                    return;
                }
                return;
            }
            var backBtn = ev.target.closest ? ev.target.closest("[data-fg='back']") : null;
            if (backBtn) {
                ev.preventDefault();
                if (backBtn.getAttribute("aria-disabled") !== "true") triggerBack();
                return;
            }
            var pickBtn = ev.target.closest ? ev.target.closest("button[data-pick]") : null;
            if (pickBtn) {
                var dataPick = pickBtn.getAttribute("data-pick");
                if (dataPick !== "skip" && dataPick !== "no_access") return;
                ev.preventDefault();
                var form = pickBtn.closest("form[data-fg='answer']");
                if (form) submitAnswerForm(form, { pick: dataPick }, pickBtn);
                return;
            }
            var clearFocusBtn = ev.target.closest ? ev.target.closest("[data-fg='clear-focus']") : null;
            if (clearFocusBtn) {
                ev.preventDefault();
                triggerNext(clearFocusBtn);
                return;
            }
            var exitTrigger = ev.target.closest ? ev.target.closest("[data-game-exit]") : null;
            if (exitTrigger && !ev.metaKey && !ev.ctrlKey && !ev.shiftKey && !ev.altKey) {
                ev.preventDefault();
                openExitRecap(exitTrigger.getAttribute("href") || "");
            }
        });

        hostEl.addEventListener("change", function (ev) {
            if (!opts.isActive || !opts.isActive()) return;
            var target = ev.target;
            if (target && target.name === "pick" && target.form) {
                if (needsSourceOpen(target.form)) {
                    target.checked = false;
                    remindOpenSource(target.form);
                    return;
                }
                syncOptionSelection(target.form);
                var answer = target.form.querySelector("[data-testid='fg-answer']");
                if (answer) answer.disabled = false;
                var other = target.form.querySelector("[data-fg='else']");
                if (other) other.hidden = target.value !== "no" && target.value !== "none";
            }
        });

        hostEl.addEventListener("submit", function (ev) {
            if (!opts.isActive || !opts.isActive()) return;
            var form = ev.target;
            var kind = form && form.getAttribute ? form.getAttribute("data-fg") : "";
            if (!kind) return;
            ev.preventDefault();
            if (kind === "answer") {
                if (needsSourceOpen(form)) {
                    remindOpenSource(form);
                    return;
                }
                if (!form.querySelector("input[name='pick']:checked")) return;
                submitAnswerForm(form, {}, ev.submitter || form.querySelector("[data-testid='fg-answer']"));
            } else if (kind === "next") {
                triggerNext(ev.submitter || form.querySelector("[data-testid='fg-next']"));
            } else if (kind === "flag") {
                var flagUrl = form.getAttribute("action") || "";
                if (!flagUrl) return;
                fetch(flagUrl, {
                    method: "POST",
                    body: new FormData(form),
                    credentials: "same-origin",
                    headers: { "X-CSRFToken": readCsrf(form) },
                }).then(function (r) { return r.json().catch(function () { return {}; }).then(function (b) { return { ok: r.ok, body: b }; }); })
                  .then(function (res) {
                      if (!res.ok) return;
                      var box = form.closest("[data-fg='flag-box']");
                      if (box && typeof res.body.flag === "string") box.innerHTML = res.body.flag;
                  });
            }
        });

        function handleEscape() {
            if (window.FlagFactModal && window.FlagFactModal.isOpen()) {
                window.FlagFactModal.close();
                return true;
            }
            if (isPreviousViewOpen(prevDialog)) {
                closePreviousDialog();
                return true;
            }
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
            if (window.FlagFactModal && window.FlagFactModal.isOpen()) {
                return true;
            }
            var target = event.target;
            if (isTyping(target) || (target && target.tagName === "OPTION")) return false;
            if (event.key === "Backspace" && (event.shiftKey || (target && target.tagName === "SELECT"))) return false;
            var key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
            if (isPreviousViewOpen(prevDialog)) {
                var prevBodyEl = document.getElementById("fg-previous-body") || prevDialog;
                if (isKey("back", key) || (isKey("next", key) && !isInteractive(target))) {
                    event.preventDefault();
                    if (!event.repeat) closePreviousDialog();
                } else if (isKey("open", key)) {
                    var prevOpenLink = prevBodyEl.querySelector("[data-testid='fg-open']");
                    if (prevOpenLink) {
                        event.preventDefault();
                        if (!event.repeat) prevOpenLink.click();
                    }
                } else if (isKey("report", key)) {
                    var prevFlagBtn = prevBodyEl.querySelector("[data-flag-fact-open]:not(:disabled)");
                    if (prevFlagBtn) {
                        event.preventDefault();
                        if (!event.repeat) prevFlagBtn.click();
                    }
                }
                return true;
            }
            if (busy) return true;
            if (isKey("back", key)) {
                if (triggerBack()) event.preventDefault();
                return true;
            }
            var answerForm = cardEl.querySelector("form[data-fg='answer']");
            if (answerForm) {
                if (/^[1-9]$/.test(key)) {
                    var radios = answerForm.querySelectorAll("input[name='pick']");
                    var pickIdx = Number(key) - 1;
                    if (pickIdx >= 0 && pickIdx < radios.length) {
                        event.preventDefault();
                        if (needsSourceOpen(answerForm)) {
                            remindOpenSource(answerForm);
                            return true;
                        }
                        selectRadio(radios[pickIdx]);
                    }
                    return true;
                }
                if (isKey("up", key) || isKey("left", key)) {
                    event.preventDefault();
                    if (needsSourceOpen(answerForm)) {
                        remindOpenSource(answerForm);
                        return true;
                    }
                    stepPick(answerForm, -1);
                    return true;
                }
                if (isKey("down", key) || isKey("right", key)) {
                    event.preventDefault();
                    if (needsSourceOpen(answerForm)) {
                        remindOpenSource(answerForm);
                        return true;
                    }
                    stepPick(answerForm, 1);
                    return true;
                }
                if (isKey("open", key)) {
                    var openLink = answerForm.querySelector("[data-testid='fg-open']");
                    if (openLink) {
                        event.preventDefault();
                        if (!event.repeat) {
                            markSourceOpened(answerForm);
                            openLink.click();
                        }
                    }
                    return true;
                }
                if (isKey("skip", key)) {
                    var skipBtn = answerForm.querySelector("[data-testid='fg-skip']");
                    if (skipBtn) {
                        event.preventDefault();
                        if (!event.repeat && performance.now() >= readyAt) submitAnswerForm(answerForm, { pick: "skip" }, skipBtn);
                    }
                    return true;
                }
                if (key === " ") {
                    if (needsSourceOpen(answerForm) && target && ((target.tagName === "INPUT" && target.type === "radio") || (target.closest && target.closest(".fg-option")))) {
                        event.preventDefault();
                        if (!event.repeat) remindOpenSource(answerForm);
                        return true;
                    }
                    return false;
                }
                if (key === "Enter") {
                    if (!isInteractive(target) || (target.tagName === "INPUT" && target.type === "radio")) {
                        if (needsSourceOpen(answerForm)) {
                            event.preventDefault();
                            if (!event.repeat) remindOpenSource(answerForm);
                            return true;
                        }
                        if (answerForm.querySelector("input[name='pick']:checked")) {
                            event.preventDefault();
                            if (!event.repeat && performance.now() >= readyAt) {
                                submitAnswerForm(answerForm, {}, answerForm.querySelector("[data-testid='fg-answer']"));
                            }
                        }
                    }
                    return true;
                }
                return false;
            }
            if (isKey("open", key)) {
                var resOpen = cardEl.querySelector("[data-testid='fg-open']");
                if (resOpen) {
                    event.preventDefault();
                    if (!event.repeat) resOpen.click();
                }
                return true;
            }
            if (isKey("report", key)) {
                var flagBtn = cardEl.querySelector("[data-flag-fact-open]:not(:disabled)");
                if (flagBtn) {
                    event.preventDefault();
                    if (!event.repeat) flagBtn.click();
                } else {
                    var flagDetails = cardEl.querySelector("[data-testid='fg-flag']");
                    if (flagDetails) {
                        event.preventDefault();
                        if (!event.repeat) {
                            flagDetails.open = !flagDetails.open;
                            if (flagDetails.open) flagDetails.scrollIntoView({ block: "nearest" });
                        }
                    }
                }
                return true;
            }
            var nextBtn = cardEl.querySelector("[data-testid='fg-next']");
            if (nextBtn && isKey("next", key) && !isInteractive(target)) {
                event.preventDefault();
                if (!event.repeat) triggerNext(nextBtn);
                return true;
            }
            return false;
        }

        return {
            mountHtml: mountHtml,
            handleKeydown: handleKeydown,
            handleEscape: handleEscape,
            openPrevious: function () { return openPreviousDialogWith(lastResultHtml); },
            closePrevious: closePreviousDialog,
            isPreviousOpen: function () { return isPreviousViewOpen(prevDialog); },
            hasPrevious: function () { return Boolean(lastResultHtml); },
            syncBackButton: syncBackButton,
        };
    }

    window.FactGameCard = {
        createHost: createEmbeddedHost,
        openPrevious: openPreviousDialogWith,
        closePrevious: closePreviousDialog,
        isPreviousOpen: isPreviousViewOpen,
    };

    var root = document.getElementById("fact-game");
    if (!root) {
        return;
    }
    // Computer with fine pointer + hover: show inline .kbd key caps (hidden on touch screens via CSS too)
    var HAS_KEYBOARD = window.matchMedia && window.matchMedia("(hover: hover) and (pointer: fine)").matches;
    if (root.classList) {
        root.classList.toggle("has-kbd", Boolean(HAS_KEYBOARD));
    }
    root.addEventListener("click", function (event) {
        var tourBtn = event.target && event.target.closest ? event.target.closest("[data-fg-tour]") : null;
        if (tourBtn) {
            event.preventDefault();
            var infoDlg = document.getElementById("fg-info-dialog");
            if (infoDlg && infoDlg.open) {
                if (typeof infoDlg.close === "function") infoDlg.close();
                else infoDlg.removeAttribute("open");
            }
            if (window.gameTour && typeof window.gameTour.open === "function") {
                window.gameTour.open();
            }
            return;
        }
        var consentBtn = event.target && event.target.closest ? event.target.closest("[data-open-consent]") : null;
        if (consentBtn) {
            var openInfoDlg = consentBtn.closest ? consentBtn.closest("#fg-info-dialog") : document.getElementById("fg-info-dialog");
            if (openInfoDlg && openInfoDlg.open) {
                if (typeof openInfoDlg.close === "function") openInfoDlg.close();
                else openInfoDlg.removeAttribute("open");
            }
            return;
        }
        var exitTrigger = event.target && event.target.closest ? event.target.closest("[data-game-exit]") : null;
        if (exitTrigger && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
            event.preventDefault();
            openExitRecap(exitTrigger.getAttribute("href") || root.getAttribute("data-home-url") || "");
            return;
        }
    });
    var card = document.getElementById("fg-card");
    if (!card) {
        return;
    }
    var prevDialog = document.getElementById("fg-previous-dialog");
    var lastResultHtml = "";
    var stateForm = document.getElementById("fg-state-form");
    var stage = document.getElementById("fg-stage");
    var reading = document.getElementById("fg-reading");
    var toasts = document.getElementById("fg-toasts");
    var goalChip = document.getElementById("fg-goal-chip");
    var goalFlame = document.getElementById("fg-goal-flame");
    var goalText = document.getElementById("fg-goal-text");
    var goalCheck = document.getElementById("fg-goal-check");
    var levelBar = document.getElementById("fg-level-bar");
    var nextUrl = root.getAttribute("data-next") || (stateForm ? stateForm.action : "");
    var MASH_GUARD_MS = 400;
    var MAX_SESSION_HISTORY = 2;
    var STREAK_STEPS = [[100, "excellent"], [30, "great"], [14, "good"], [7, "decent"], [3, "fair"]];
    var shownAt = Date.now();
    var readyAt = performance.now() + MASH_GUARD_MS;
    var pressed = null;   // the button that sent a form, where the browser does not say (event.submitter)
    var busy = false;
    var prefetchGen = 0;
    var prefetchedBody = null;
    var prefetchedPromise = null;
    var prefetchController = null;
    var resetActiveFocus = null;
    var sessionHistory = [];
    var previousDialog = document.getElementById("fg-previous-dialog");
    var previousBody = document.getElementById("fg-previous-body");
    var previousClose = document.getElementById("fg-previous-close");
    var previousDone = document.getElementById("fg-previous-done");

    function streakStep(days) {
        var n = days || 0;
        for (var i = 0; i < STREAK_STEPS.length; i++) {
            if (n >= STREAK_STEPS[i][0]) {
                return STREAK_STEPS[i][1];
            }
        }
        return "none";
    }

    function clearPrefetch() {
        prefetchGen += 1;
        if (prefetchController) {
            try { prefetchController.abort(); } catch (e) { /* ignore */ }
            prefetchController = null;
        }
        prefetchedBody = null;
        prefetchedPromise = null;
    }

    function updateProgressBar(prog) {
        if (!prog) {
            return;
        }
        if (goalText && prog.today !== undefined && prog.goal !== undefined) {
            goalText.textContent = String(prog.today) + " today \u00b7 goal " + String(prog.goal);
        }
        if (goalChip && prog.goal_met !== undefined) {
            var lit = Boolean(prog.goal_met);
            var wasLit = goalChip.classList.contains("lit");
            var streak = prog.streak !== undefined ? prog.streak : Number(goalChip.getAttribute("data-streak") || 0);
            var step = prog.streak_step || streakStep(streak);
            goalChip.setAttribute("data-streak", String(streak));
            if (lit && !wasLit) {
                goalChip.classList.remove("pop");
                void goalChip.offsetWidth;
                goalChip.classList.add("pop");
            }
            goalChip.classList.toggle("lit", lit);
            Array.prototype.slice.call(goalChip.classList).forEach(function (cls) {
                if (cls.indexOf("scale-") === 0) {
                    goalChip.classList.remove(cls);
                }
            });
            if (lit) {
                goalChip.classList.add("scale-chip-" + step);
                if (step === "excellent") {
                    goalChip.classList.add("scale-glow");
                }
            }
            if (goalFlame) {
                goalFlame.className = "fi fi-rr-flame fg-goal-flame scale-" + step;
            }
            if (goalCheck) {
                goalCheck.hidden = !lit;
            }
            if (prog.today !== undefined && prog.goal !== undefined) {
                goalChip.title = String(streak) + "-day streak. " + String(prog.today) + " of " + String(prog.goal) + " today." + (lit ? " Today's goal done!" : "");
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

    function csrfToken() {
        var inp = stateForm ? stateForm.querySelector("input[name='csrfmiddlewaretoken']") : null;
        return inp ? inp.value : "";
    }

    function stateInput(name) {
        return stateForm ? stateForm.querySelector("input[name='" + name + "']") : null;
    }

    function setState(name, value) {
        var inp = stateInput(name);
        if (inp) {
            inp.value = value || "";
        }
    }

    function getState(name) {
        var inp = stateInput(name);
        return inp ? inp.value : "";
    }

    function post(form, extra, signal) {
        var data = new FormData(form);
        Object.keys(extra || {}).forEach(function (name) {
            data.set(name, extra[name]);
        });
        var opts = { method: "POST", body: data, credentials: "same-origin" };
        if (signal) {
            opts.signal = signal;
        }
        return fetch(form.action, opts).then(function (response) {
            return response.json().then(function (body) {
                body.ok = response.ok;
                body.status = response.status;
                return body;
            });
        });
    }

    function postNextOnly(signal) {
        // Routine next/prefetch sends ONLY CSRF (never focus/group) so GamePreference is never overwritten
        var silent = Boolean(arguments[1]);
        var data = new FormData();
        data.set("csrfmiddlewaretoken", csrfToken());
        var opts = { method: "POST", body: data, credentials: "same-origin" };
        if (silent) {
            opts.headers = { "X-Background-Prefetch": "1" };
        }
        if (signal) {
            opts.signal = signal;
        }
        return fetch(nextUrl, opts).then(function (response) {
            return response.json().then(function (body) {
                body.ok = response.ok;
                body.status = response.status;
                return body;
            });
        });
    }

    function setFormSpin(form, on) {
        if (!form || !form.querySelector) {
            return;
        }
        var spin = form.querySelector("[data-fg-spin]");
        if (spin) {
            spin.hidden = !on;
        }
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

    function prefetchNext() {
        if (!nextUrl) {
            return;
        }
        clearPrefetch();
        var gen = prefetchGen;
        var ctrl = typeof AbortController === "function" ? new AbortController() : null;
        prefetchController = ctrl;
        prefetchedPromise = postNextOnly(ctrl ? ctrl.signal : null, true).then(function (body) {
            if (gen === prefetchGen && body && body.ok && body.card !== undefined) {
                prefetchedBody = body;
                return body;
            }
            return null;
        }).catch(function () {
            return null;
        }).then(function (result) {
            if (gen === prefetchGen) {
                prefetchedPromise = null;
                prefetchController = null;
            }
            return result;
        });
    }

    function earlierHistoryEntry() {
        var currentRes = card.querySelector("[data-testid='fg-result']");
        if (!sessionHistory.length) {
            return (!currentRes && lastResultHtml) ? { rowId: "", html: lastResultHtml } : null;
        }
        if (currentRes) {
            var curId = String(currentRes.getAttribute("data-fg-row-id") || "");
            var last = sessionHistory[sessionHistory.length - 1];
            if (!curId || last.rowId === curId) {
                return sessionHistory.length > 1 ? sessionHistory[sessionHistory.length - 2] : null;
            }
        }
        return sessionHistory[sessionHistory.length - 1];
    }

    function hasEarlierReview() {
        return Boolean(earlierHistoryEntry());
    }

    function syncBackButton() {
        var hasHistory = hasEarlierReview();
        card.querySelectorAll("[data-testid='fg-back']").forEach(function (cardBackBtn) {
            cardBackBtn.setAttribute("aria-disabled", hasHistory ? "false" : "true");
            if (cardBackBtn.classList && cardBackBtn.classList.contains("fg-empty-back")) {
                cardBackBtn.hidden = !hasHistory;
            }
        });
    }

    function recordSessionResult(html) {
        var resultEl = card.querySelector("[data-testid='fg-result']");
        if (!resultEl || !html) {
            return;
        }
        var rowId = String(resultEl.getAttribute("data-fg-row-id") || "");
        if (!rowId) {
            return;
        }
        var existingIdx = -1;
        for (var i = 0; i < sessionHistory.length; i++) {
            if (sessionHistory[i].rowId === rowId) {
                existingIdx = i;
                break;
            }
        }
        if (existingIdx !== -1) {
            sessionHistory[existingIdx].html = html;
        } else {
            sessionHistory.push({ rowId: rowId, html: html });
            if (sessionHistory.length > MAX_SESSION_HISTORY) {
                sessionHistory.shift();
            }
        }
        syncBackButton();
    }

    function openPreviousDialog() {
        if (!previousDialog) {
            return;
        }
        var entry = earlierHistoryEntry();
        if (!entry || !entry.html) {
            return;
        }
        openPreviousDialogWith(entry.html);
    }

    function show(body) {
        if (body.card !== undefined) {
            card.innerHTML = body.card;
            applyFlaggedStateIn(card);
            recordSessionResult(body.card);
            shownAt = Date.now();
            readyAt = performance.now() + MASH_GUARD_MS;
            if (card.querySelector("[data-testid='fg-result']")) {
                lastResultHtml = body.card;
            }
            var ansForm = card.querySelector("form[data-fg='answer']");
            if (ansForm) {
                syncOptionSelection(ansForm);
            }
            syncBackButton();
            if (stage && stage.scrollTop > 0) {
                stage.scrollTop = 0;
            } else if (card.getBoundingClientRect().top < 0) {
                card.scrollIntoView({ block: "start" });
            }
            if (card.querySelector("[data-fg='next']")) {
                prefetchNext();
            }
            if (typeof document.dispatchEvent === "function" && typeof CustomEvent === "function") {
                document.dispatchEvent(new CustomEvent("game:item-shown"));
            }
        }
        if (body.reading !== undefined && reading) {
            reading.innerHTML = body.reading;
            applyFlaggedStateIn(reading);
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

    function consumeNext(form, triggerBtn) {
        if (busy) {
            return;
        }
        var activeBtn = triggerBtn
            || (form && form.querySelector ? form.querySelector("[data-testid='fg-next']") : null)
            || (card ? card.querySelector("[data-testid='fg-next']") : null);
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
            if (activeBtn) {
                setButtonBusy(activeBtn, true);
            } else {
                setFormSpin(form, true);
            }
            startTabLoading();
            card.setAttribute("aria-busy", "true");
            if (form && form.setAttribute) {
                form.setAttribute("aria-busy", "true");
            }
            pending.then(function (result) {
                busy = false;
                if (activeBtn) {
                    setButtonBusy(activeBtn, false);
                } else {
                    setFormSpin(form, false);
                }
                stopTabLoading();
                card.removeAttribute("aria-busy");
                if (form && form.removeAttribute) {
                    form.removeAttribute("aria-busy");
                }
                if (gen !== prefetchGen) {
                    return;
                }
                if (result && result.ok) {
                    clearPrefetch();
                    show(result);
                } else {
                    sendNextOnly(form, activeBtn);
                }
            });
            return;
        }
        sendNextOnly(form, activeBtn);
    }

    function sendNextOnly(form, triggerBtn) {
        if (busy || !nextUrl) {
            return;
        }
        var activeBtn = triggerBtn
            || (form && form.querySelector ? form.querySelector("[data-testid='fg-next']") : null)
            || (card ? card.querySelector("[data-testid='fg-next']") : null);
        busy = true;
        if (activeBtn) {
            setButtonBusy(activeBtn, true);
        } else {
            setFormSpin(form, true);
        }
        startTabLoading();
        card.setAttribute("aria-busy", "true");
        if (form && form.setAttribute) {
            form.setAttribute("aria-busy", "true");
        }
        function retry() {
            sendNextOnly(form, activeBtn);
        }
        postNextOnly(null).then(function (body) {
            if (body.ok) {
                show(body);
            } else {
                fail(form, body.error, body.status >= 500 ? retry : null);
            }
        }).catch(function () {
            fail(form, "", retry);
        }).then(function () {
            busy = false;
            if (activeBtn) {
                setButtonBusy(activeBtn, false);
            } else {
                setFormSpin(form, false);
            }
            stopTabLoading();
            card.removeAttribute("aria-busy");
            if (form && form.removeAttribute) {
                form.removeAttribute("aria-busy");
            }
        });
    }

    function fail(form, message, retryFn) {
        var text = message || "Could not reach the server. Please try again.";
        var box = (form && form.querySelector ? form.querySelector(".fg-error") : null) || card.querySelector(".fg-error");
        if (box) {
            renderInlineError(box, text, retryFn);
            return;
        }
        card.textContent = "";
        var panel = document.createElement("div");
        panel.className = "fg-card";
        panel.setAttribute("data-testid", "fg-network-error");
        var p = document.createElement("p");
        p.className = "fg-error";
        p.setAttribute("role", "alert");
        p.textContent = text;
        panel.appendChild(p);
        if (retryFn) {
            var actions = document.createElement("div");
            actions.className = "fg-actions";
            actions.appendChild(makeRetryButton(retryFn));
            panel.appendChild(actions);
        }
        card.appendChild(panel);
    }

    function send(form, extra, done, triggerBtn) {
        if (busy) {
            return;
        }
        var activeBtn = triggerBtn || (form && form.getAttribute && form.getAttribute("data-fg") === "answer" ? resolveAnswerTrigger(form, extra, null) : null);
        busy = true;
        if (activeBtn) {
            setButtonBusy(activeBtn, true);
        } else {
            setFormSpin(form, true);
        }
        startTabLoading();
        card.setAttribute("aria-busy", "true");
        if (form && form.setAttribute) {
            form.setAttribute("aria-busy", "true");
        }
        function retry() {
            send(form, extra, done, activeBtn);
        }
        post(form, extra).then(function (body) {
            if (body.ok) {
                if (
                    form
                    && form.getAttribute
                    && form.getAttribute("data-fg") === "answer"
                    && window.GameProgressPopover
                    && typeof window.GameProgressPopover.recordAnswer === "function"
                ) {
                    if (body.progress) {
                        window.GameProgressPopover.recordAnswer(true);
                    } else if (extra && (extra.pick === "skip" || extra.pick === "no_access")) {
                        window.GameProgressPopover.recordAnswer(false);
                    }
                }
                done(body);
            } else if (body.requires_source) {
                remindOpenSource(form);
            } else {
                fail(form, body.error, body.status >= 500 ? retry : null);
            }
        }).catch(function () {
            fail(form, "", retry);
        }).then(function () {
            busy = false;
            if (activeBtn) {
                setButtonBusy(activeBtn, false);
            } else {
                setFormSpin(form, false);
            }
            stopTabLoading();
            card.removeAttribute("aria-busy");
            if (form && form.removeAttribute) {
                form.removeAttribute("aria-busy");
            }
        });
    }

    function goSameOrigin(targetUrl) {
        if (!targetUrl) {
            return;
        }
        try {
            var u = new URL(targetUrl, window.location.href);
            if (u.origin === window.location.origin && (u.protocol === "http:" || u.protocol === "https:")) {
                window.location.assign(u.href);
            }
        } catch (e) { /* ignore invalid URL */ }
    }

    function updateFocusButton(topicVal, groupVal) {
        var btn = document.getElementById("fg-focus-btn");
        var lbl = document.getElementById("fg-focus-btn-label");
        if (!btn || !lbl) {
            return;
        }
        var parts = [];
        if (groupVal) {
            var colon = groupVal.indexOf(":");
            parts.push(colon > 0 ? groupVal.slice(colon + 1) : groupVal);
        }
        if (topicVal) {
            var topicSel = document.getElementById("fg-focus");
            var topicText = "";
            if (topicSel) {
                for (var i = 0; i < topicSel.options.length; i++) {
                    if (topicSel.options[i].value === topicVal) {
                        topicText = topicSel.options[i].textContent.replace(/\s*\(Level \d+\)$/, "").trim();
                        break;
                    }
                }
            }
            if (topicText) {
                parts.push(topicText);
            }
        }
        var summary = parts.join(" \u00b7 ");
        lbl.textContent = summary || "Focus";
        btn.classList.toggle("fg-focus-btn-active", Boolean(summary));
    }

    root.addEventListener("click", function (event) {
        var openLink = event.target.closest ? event.target.closest("[data-testid='fg-open']") : null;
        if (openLink) {
            var openForm = openLink.closest("form[data-fg='answer']");
            if (openForm) {
                markSourceOpened(openForm);
            }
            return;
        }
        var optHit = event.target.closest ? event.target.closest(".fg-option, input[name='pick']") : null;
        if (optHit) {
            var optForm = optHit.closest("form[data-fg='answer']");
            if (optForm && needsSourceOpen(optForm)) {
                event.preventDefault();
                remindOpenSource(optForm);
                return;
            }
            return;
        }
        var clearBtn = event.target.closest ? event.target.closest("[data-fg='clear-focus']") : null;
        if (clearBtn) {
            event.preventDefault();
            if (typeof resetActiveFocus === "function") {
                resetActiveFocus();
                return;
            }
            var topicSel = document.getElementById("fg-focus");
            if (topicSel) {
                topicSel.value = "";
            }
            var groupSel = document.getElementById("fg-group");
            if (groupSel) {
                groupSel.value = "";
            }
            setState("focus", "");
            setState("group", "");
            updateFocusButton("", "");
            clearPrefetch();
            if (stateForm) {
                send(stateForm, { focus: "", group: "" }, show, clearBtn);
            }
            return;
        }
        var cardBack = event.target.closest ? event.target.closest("[data-fg='back']") : null;
        if (cardBack) {
            event.preventDefault();
            if (cardBack.getAttribute("aria-disabled") !== "true") {
                openPreviousDialog();
            }
            return;
        }
        var pickBtn = event.target.closest ? event.target.closest("button[data-pick]") : null;
        if (pickBtn) {
            var dataPick = pickBtn.getAttribute("data-pick");
            if (dataPick !== "skip" && dataPick !== "no_access") {
                return;
            }
            event.preventDefault();
            var pickForm = pickBtn.closest("form[data-fg='answer']");
            if (pickForm && performance.now() >= readyAt) {
                pressed = pickBtn;
                clearPrefetch();
                send(pickForm, { seconds: String(Math.round((Date.now() - shownAt) / 1000)), pick: dataPick }, show, pickBtn);
                pressed = null;
            }
            return;
        }
        var button = event.target.closest ? event.target.closest("button[type='submit']") : null;
        pressed = button || null;
    });

    root.addEventListener("change", function (event) {
        var target = event.target;
        if (target.name === "pick" && target.form) {
            if (needsSourceOpen(target.form)) {
                target.checked = false;
                remindOpenSource(target.form);
                return;
            }
            syncOptionSelection(target.form);
            var answer = target.form.querySelector("[data-testid='fg-answer']");
            if (answer) {
                answer.disabled = false;
            }
            var other = target.form.querySelector("[data-fg='else']");   // "it says something else" or "none of these"
            if (other) {
                other.hidden = target.value !== "no" && target.value !== "none";
            }
        }
    });

    root.addEventListener("submit", function (event) {
        var form = event.target;
        var kind = form.getAttribute("data-fg");
        if (!kind) {
            return;
        }
        event.preventDefault();
        var by = event.submitter || (pressed && form.contains && form.contains(pressed) ? pressed : null);
        pressed = null;
        if (kind === "answer") {
            var extra = { seconds: String(Math.round((Date.now() - shownAt) / 1000)) };
            var isSkipSubmit = Boolean(by && by.name === "pick" && (by.value === "skip" || by.value === "no_access"));
            if (!isSkipSubmit && needsSourceOpen(form)) {
                remindOpenSource(form);
                return;
            }
            if (by && by.name) {
                extra[by.name] = by.value;   // Skip
            } else if (!form.querySelector("input[name='pick']:checked")) {
                return;
            }
            clearPrefetch();
            send(form, extra, show, by || resolveAnswerTrigger(form, extra, null));
        } else if (kind === "next") {
            consumeNext(form, by || form.querySelector("[data-testid='fg-next']"));
        } else {
            clearPrefetch();
            send(form, {}, show, by);
        }
    });

    // Lone Ctrl tap toggles Back (previous round), matching game_play.html
    var ctrlAlone = false;
    document.addEventListener("keydown", function (event) {
        ctrlAlone = event.key === "Control" && !event.repeat ? true : (event.key === "Control" && ctrlAlone);
    }, true);
    document.addEventListener("keyup", function (event) {
        if (event.key !== "Control" || !ctrlAlone) return;
        ctrlAlone = false;
        if (isTyping(event.target)) return;
        if (document.querySelector("[data-overlay-open]")) return;
        if (window.FlagFactModal && window.FlagFactModal.isOpen()) return;
        if (isPreviousViewOpen(prevDialog)) {
            closePreviousDialog();
            return;
        }
        if (document.querySelector("dialog[open]")) return;
        var modePicker = document.getElementById("game-mode-picker");
        if (modePicker && modePicker.open) return;
        if (hasEarlierReview()) openPreviousDialog();
    });
    window.addEventListener("blur", function () { ctrlAlone = false; });

    document.addEventListener("keydown", function (event) {
        if (event.key === "Escape") {
            var openDialog = document.querySelector("dialog[open]");
            if (openDialog) {
                event.preventDefault();
                if (typeof openDialog.close === "function") {
                    openDialog.close();
                } else {
                    openDialog.removeAttribute("open");
                }
                return;
            }
            if (window.GameProgressPopover && typeof window.GameProgressPopover.isOpen === "function" && window.GameProgressPopover.isOpen()) {
                event.preventDefault();
                window.GameProgressPopover.close();
                return;
            }
            if (isPreviousViewOpen(previousDialog)) {
                event.preventDefault();
                closePreviousDialog();
                return;
            }
            if (!event.ctrlKey && !event.metaKey && !event.altKey && !isTyping(event.target)) {
                event.preventDefault();
                if (window.GameExitModal && typeof window.GameExitModal.open === "function") {
                    window.GameExitModal.open({
                        onConfetti: function () {
                            if (window.GameConfetti) {
                                window.GameConfetti.burst();
                            }
                        },
                    });
                } else {
                    var homeUrl = root.getAttribute("data-home-url") || "";
                    if (homeUrl) {
                        goSameOrigin(homeUrl);
                    }
                }
            }
            return;
        }
        if (window.FlagFactModal && window.FlagFactModal.isOpen()) {
            return;
        }
        if (isPreviousViewOpen(previousDialog)) {
            if (
                !event.ctrlKey
                && !event.metaKey
                && !event.altKey
                && !isTyping(event.target)
                && !(event.target && event.target.tagName === "OPTION")
                && !(event.key === "Backspace" && (event.shiftKey || (event.target && event.target.tagName === "SELECT")))
            ) {
                var pkey = event.key.length === 1 ? event.key.toLowerCase() : event.key;
                var prevBodyEl = document.getElementById("fg-previous-body") || previousDialog;
                if (isKey("back", pkey) || (isKey("next", pkey) && !isInteractive(event.target))) {
                    event.preventDefault();
                    if (!event.repeat) closePreviousDialog();
                } else if (isKey("open", pkey)) {
                    var prevOpenLink = prevBodyEl.querySelector("[data-testid='fg-open']");
                    if (prevOpenLink) {
                        event.preventDefault();
                        if (!event.repeat) prevOpenLink.click();
                    }
                } else if (isKey("report", pkey)) {
                    var prevFlagBtn = prevBodyEl.querySelector("[data-flag-fact-open]:not(:disabled)");
                    if (prevFlagBtn) {
                        event.preventDefault();
                        if (!event.repeat) prevFlagBtn.click();
                    }
                }
            }
            return;
        }
        if (document.querySelector("dialog[open]") || document.querySelector("[data-overlay-open]")) {
            return;
        }
        var modePicker = document.getElementById("game-mode-picker");
        if (modePicker && modePicker.open) {
            return;
        }
        if (busy || event.ctrlKey || event.metaKey || event.altKey || event.defaultPrevented) {
            return;
        }
        var target = event.target;
        if (isTyping(target) || (target && target.tagName === "OPTION")) {
            return;
        }
        if (event.key === "Backspace" && (event.shiftKey || (target && target.tagName === "SELECT"))) {
            return;
        }
        var key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
        if (isKey("back", key)) {
            if (hasEarlierReview()) {
                event.preventDefault();
                if (!event.repeat) {
                    openPreviousDialog();
                }
            }
            return;
        }
        var answerForm = card.querySelector("form[data-fg='answer']");
        if (answerForm) {
            if (/^[1-9]$/.test(key)) {
                var radios = answerForm.querySelectorAll("input[name='pick']");
                var pickIdx = Number(key) - 1;
                if (pickIdx >= 0 && pickIdx < radios.length) {
                    event.preventDefault();
                    if (needsSourceOpen(answerForm)) {
                        remindOpenSource(answerForm);
                        return;
                    }
                    selectRadio(radios[pickIdx]);
                }
                return;
            }
            if (isKey("up", key) || isKey("left", key)) {
                event.preventDefault();
                if (needsSourceOpen(answerForm)) {
                    remindOpenSource(answerForm);
                    return;
                }
                stepPick(answerForm, -1);
                return;
            }
            if (isKey("down", key) || isKey("right", key)) {
                event.preventDefault();
                if (needsSourceOpen(answerForm)) {
                    remindOpenSource(answerForm);
                    return;
                }
                stepPick(answerForm, 1);
                return;
            }
            if (isKey("open", key)) {
                var openLink = answerForm.querySelector("[data-testid='fg-open']");
                if (openLink) {
                    event.preventDefault();
                    if (!event.repeat) {
                        markSourceOpened(answerForm);
                        openLink.click();
                    }
                }
                return;
            }
            if (isKey("skip", key)) {
                var skipBtn = answerForm.querySelector("[data-testid='fg-skip']");
                if (skipBtn) {
                    event.preventDefault();
                    if (event.repeat || performance.now() < readyAt) {
                        return;
                    }
                    pressed = skipBtn;
                    clearPrefetch();
                    send(answerForm, { seconds: String(Math.round((Date.now() - shownAt) / 1000)), pick: "skip" }, show, skipBtn);
                    pressed = null;
                }
                return;
            }
            if (key === " ") {
                if (needsSourceOpen(answerForm) && target && ((target.tagName === "INPUT" && target.type === "radio") || (target.closest && target.closest(".fg-option")))) {
                    event.preventDefault();
                    if (!event.repeat) {
                        remindOpenSource(answerForm);
                    }
                }
                return;
            }
            if (key === "Enter") {
                if (!isInteractive(target) || (target.tagName === "INPUT" && target.type === "radio")) {
                    if (needsSourceOpen(answerForm)) {
                        event.preventDefault();
                        if (!event.repeat) {
                            remindOpenSource(answerForm);
                        }
                        return;
                    }
                    if (answerForm.querySelector("input[name='pick']:checked")) {
                        event.preventDefault();
                        if (event.repeat || performance.now() < readyAt) {
                            return;
                        }
                        clearPrefetch();
                        send(answerForm, { seconds: String(Math.round((Date.now() - shownAt) / 1000)) }, show, answerForm.querySelector("[data-testid='fg-answer']"));
                    }
                }
            }
            return;
        }
        if (isKey("open", key)) {
            var resOpen = card.querySelector("[data-testid='fg-open']");
            if (resOpen) {
                event.preventDefault();
                if (!event.repeat) {
                    resOpen.click();
                }
            }
            return;
        }
        if (isKey("report", key)) {
            var flagBtn = card.querySelector("[data-flag-fact-open]:not(:disabled)");
            if (flagBtn) {
                event.preventDefault();
                if (!event.repeat) {
                    flagBtn.click();
                }
            } else {
                var flagDetails = card.querySelector("[data-testid='fg-flag']");
                if (flagDetails && flagDetails.tagName === "DETAILS") {
                    event.preventDefault();
                    if (!event.repeat) {
                        flagDetails.open = !flagDetails.open;
                        if (flagDetails.open) flagDetails.scrollIntoView({ block: "nearest" });
                    }
                }
            }
            return;
        }
        var nextBtn = card.querySelector("[data-testid='fg-next']");
        if (nextBtn && isKey("next", key) && !isInteractive(target)) {
            event.preventDefault();
            if (event.repeat || performance.now() < readyAt) {
                return;
            }
            var nextForm = nextBtn.form || card.querySelector("form[data-fg='next']");
            consumeNext(nextForm, nextBtn);
        }
    });

    // Unified Focus modal: stages Read about (fact type) and Taxon focus (synced with GamePreference when unlocked)
    var focusBtn = document.getElementById("fg-focus-btn");
    var focusDialog = document.getElementById("fg-focus-dialog");
    if (focusBtn && focusDialog) {
        var topicSelect = document.getElementById("fg-focus");
        var groupSelect = document.getElementById("fg-group");
        var ranksDataEl = document.getElementById("fg-focus-ranks-data");
        var activeDataEl = document.getElementById("fg-active-focus-data");
        var ranksBox = document.getElementById("fg-focus-ranks");
        var taxonSelect = document.getElementById("fg-focus-taxon");
        var hasFocusPerk = Boolean(ranksBox && taxonSelect);
        var focusRanks = [];
        try { focusRanks = ranksDataEl ? JSON.parse(ranksDataEl.textContent) : []; } catch (e) { focusRanks = []; }
        var activeFocus = null;
        try { activeFocus = activeDataEl ? JSON.parse(activeDataEl.textContent) : null; } catch (e) { activeFocus = null; }

        var focusErr = document.getElementById("fg-focus-error");
        var applyBtn = document.getElementById("fg-focus-apply");
        var clearBtn = document.getElementById("fg-focus-clear");
        var closeBtn = document.getElementById("fg-focus-close");
        var taxaUrl = root.getAttribute("data-taxa-url") || "";
        var prefsUrl = root.getAttribute("data-prefs-url") || "";
        var chosenRank = "";

        function closeFocusDialog() {
            if (typeof focusDialog.close === "function") {
                focusDialog.close();
            } else {
                focusDialog.removeAttribute("open");
            }
        }

        function showFocusError(msg) {
            if (!focusErr) return;
            focusErr.textContent = msg || "";
            focusErr.hidden = !msg;
        }

        function currentGroupState() {
            var raw = getState("group");
            if (raw && raw.indexOf(":") > 0) {
                var idx = raw.indexOf(":");
                return { rank: raw.slice(0, idx), value: raw.slice(idx + 1) };
            }
            return null;
        }

        function loadTaxa(rank, selected) {
            if (!taxonSelect) return;
            taxonSelect.innerHTML = "";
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
            ranksBox.innerHTML = "";
            focusRanks.forEach(function (r) {
                var btn = document.createElement("button");
                btn.type = "button";
                var on = r.rank === chosenRank;
                btn.className = "fg-rank-btn" + (on ? " fg-rank-active" : r.unlocked ? "" : " fg-rank-locked");
                if (r.unlocked) {
                    btn.textContent = r.rank;
                } else {
                    var lock = document.createElement("i");
                    lock.className = "fi fi-rr-lock";
                    lock.setAttribute("aria-hidden", "true");
                    btn.appendChild(lock);
                    btn.appendChild(document.createTextNode(" Level " + r.level));
                    btn.title = "Unlocks at Level " + r.level;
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

        function commitFocus(topicVal, groupVal) {
            setState("focus", topicVal);
            setState("group", groupVal);
            updateFocusButton(topicVal, groupVal);
            closeFocusDialog();
            clearPrefetch();
            if (stateForm) {
                send(stateForm, { focus: topicVal, group: groupVal }, show);
            }
        }

        function saveTaxonPrefAndCommit(payload, topicVal) {
            showFocusError("");
            applyBtn.disabled = true;
            clearBtn.disabled = true;
            fetch(prefsUrl, {
                method: "POST",
                credentials: "same-origin",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRFToken": csrfToken(),
                },
                body: JSON.stringify(payload),
            }).then(function (res) {
                return res.json().then(function (body) { return { ok: res.ok, body: body }; });
            }).then(function (res) {
                if (!res.ok) {
                    showFocusError((res.body && res.body.error) || "Could not update focus.");
                    return;
                }
                var f = res.body && res.body.prefs && res.body.prefs.focus;
                if (f && f.rank && f.value) {
                    activeFocus = { rank: f.rank, value: f.value };
                    commitFocus(topicVal, f.rank + ":" + f.value);
                } else {
                    activeFocus = null;
                    commitFocus(topicVal, "");
                }
            }).catch(function () {
                showFocusError("Could not reach the server. Please try again.");
            }).then(function () {
                clearBtn.disabled = false;
                applyBtn.disabled = false;
            });
        }

        focusBtn.addEventListener("click", function () {
            showFocusError("");
            if (topicSelect) {
                topicSelect.value = getState("focus");
            }
            if (hasFocusPerk) {
                var cur = currentGroupState();
                var unlockedRanks = focusRanks.filter(function (r) { return r.unlocked; }).map(function (r) { return r.rank; });
                chosenRank = (cur && unlockedRanks.indexOf(cur.rank) !== -1) ? cur.rank : (unlockedRanks[0] || "");
                renderRanks();
                loadTaxa(chosenRank, cur && cur.rank === chosenRank ? cur.value : "");
            } else if (groupSelect) {
                groupSelect.value = getState("group");
            }
            if (typeof focusDialog.showModal === "function") {
                focusDialog.showModal();
            } else {
                focusDialog.setAttribute("open", "");
            }
        });

        applyBtn.addEventListener("click", function () {
            var topicVal = topicSelect ? topicSelect.value : "";
            if (hasFocusPerk) {
                var taxonVal = taxonSelect ? taxonSelect.value : "";
                if (chosenRank && taxonVal) {
                    saveTaxonPrefAndCommit({ focus_rank: chosenRank, focus_value: taxonVal }, topicVal);
                } else if (activeFocus || getState("group")) {
                    saveTaxonPrefAndCommit({ focus_rank: "" }, topicVal);
                } else {
                    commitFocus(topicVal, "");
                }
                return;
            }
            var groupVal = groupSelect ? groupSelect.value : "";
            commitFocus(topicVal, groupVal);
        });

        resetActiveFocus = function () {
            activeFocus = null;
            if (topicSelect) {
                topicSelect.value = "";
            }
            if (groupSelect) {
                groupSelect.value = "";
            }
            if (hasFocusPerk) {
                saveTaxonPrefAndCommit({ focus_rank: "" }, "");
                return;
            }
            commitFocus("", "");
        };

        clearBtn.addEventListener("click", resetActiveFocus);

        if (closeBtn) {
            closeBtn.addEventListener("click", closeFocusDialog);
        }
        focusDialog.addEventListener("click", function (event) {
            if (event.target === focusDialog) {
                closeFocusDialog();
            }
        });
    }

    // Session Back review page
    if (previousDialog && !previousDialog._fgBound) {
        previousDialog._fgBound = true;
        if (previousClose) {
            previousClose.addEventListener("click", closePreviousDialog);
        }
        if (previousDone) {
            previousDone.addEventListener("click", closePreviousDialog);
        }
        previousDialog.addEventListener("click", function (event) {
            if (event.target === previousDialog && typeof previousDialog.showModal === "function") {
                closePreviousDialog();
                return;
            }
            if (event.target && event.target.closest && event.target.closest("[data-fg-previous-close]")) {
                event.preventDefault();
                closePreviousDialog();
            }
        });
    }

    // The first statement: already server-rendered on GET, or fetched if not preloaded
    if (card.getAttribute("data-fg-preloaded") === "1" && card.querySelector(".fg-card, .fg-empty-card")) {
        shownAt = Date.now();
        readyAt = performance.now() + MASH_GUARD_MS;
        var initForm = card.querySelector("form[data-fg='answer']");
        if (initForm) {
            syncOptionSelection(initForm);
        }
        syncBackButton();
        if (typeof document.dispatchEvent === "function" && typeof CustomEvent === "function") {
            document.dispatchEvent(new CustomEvent("game:item-shown"));
        }
    } else if (nextUrl) {
        sendNextOnly(stateForm);
    }
})();
