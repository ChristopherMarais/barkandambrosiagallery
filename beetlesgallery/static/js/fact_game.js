// Fact Check, the reading game (templates/beetles/fact_game.html). The server keeps each statement; this only
// asks for the next one, posts the answer, and shows the card that comes back. A card is HTML the server rendered.
(function () {
    "use strict";
    var root = document.getElementById("fact-game");
    var card = document.getElementById("fg-card");
    if (!root || !card) {
        return;
    }
    // Computer with fine pointer + hover: show inline .kbd key caps (hidden on touch screens via CSS too)
    var HAS_KEYBOARD = window.matchMedia && window.matchMedia("(hover: hover) and (pointer: fine)").matches;
    root.classList.toggle("has-kbd", Boolean(HAS_KEYBOARD));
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
    var SOURCE_REMINDER = "Open the source first before choosing an answer.";
    var MAX_SESSION_HISTORY = 25;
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
    var sourcePulseTimer = null;
    var sessionHistory = [];
    var flaggedRowIds = {};
    var previousIndex = -1;
    var backBtn = document.getElementById("fg-back-btn");
    var previousDialog = document.getElementById("fg-previous-dialog");
    var previousBody = document.getElementById("fg-previous-body");
    var previousPager = document.getElementById("fg-previous-pager");
    var previousOlder = document.getElementById("fg-previous-older");
    var previousNewer = document.getElementById("fg-previous-newer");
    var previousPos = document.getElementById("fg-previous-pos");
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
                goalChip.title = String(streak) + "-day streak. " + String(prog.today) + " of " + String(prog.goal) + " beetles today." + (lit ? " Today's goal done!" : "");
            }
        }
        if (levelBar && typeof prog.level_pct === "number") {
            var pct = Math.max(0, Math.min(100, prog.level_pct));
            levelBar.style.width = pct + "%";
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
        var data = new FormData();
        data.set("csrfmiddlewaretoken", csrfToken());
        var opts = { method: "POST", body: data, credentials: "same-origin" };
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
        if (!toasts || !ev || !ev.title) {
            return;
        }
        var box = document.createElement("div");
        box.className = "fg-toast fg-toast-" + String(ev.kind || "notice").replace(/[^a-z0-9_-]/gi, "");
        box.setAttribute("role", "status");
        if (ev.colour && /^#[0-9a-fA-F]{3,8}$/.test(ev.colour)) {
            box.style.borderLeftColor = ev.colour;
        }
        if (ev.icon && /^fi-[a-z0-9-]+$/i.test(ev.icon)) {
            var icon = document.createElement("i");
            icon.className = "fi " + ev.icon + " fg-toast-icon";
            icon.setAttribute("aria-hidden", "true");
            if (ev.colour && /^#[0-9a-fA-F]{3,8}$/.test(ev.colour)) {
                icon.style.color = ev.colour;
            }
            box.appendChild(icon);
        }
        var body = document.createElement("div");
        body.className = "fg-toast-body";
        var title = document.createElement("div");
        title.className = "fg-toast-title";
        title.textContent = ev.title;
        body.appendChild(title);
        if (ev.text) {
            var text = document.createElement("div");
            text.className = "fg-toast-text";
            text.textContent = ev.text;
            body.appendChild(text);
        }
        box.appendChild(body);
        var close = document.createElement("button");
        close.type = "button";
        close.className = "fg-toast-close";
        close.setAttribute("aria-label", "Dismiss");
        close.textContent = "\u00d7";
        var dismissed = false;
        function dismiss() {
            if (dismissed) {
                return;
            }
            dismissed = true;
            box.classList.remove("fg-toast-in");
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
                box.classList.add("fg-toast-in");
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
            if (window.GameConfetti) {
                window.GameConfetti.forEvent(ev);
            }
        });
    }

    function prefetchNext() {
        if (!nextUrl) {
            return;
        }
        clearPrefetch();
        var gen = prefetchGen;
        var ctrl = typeof AbortController === "function" ? new AbortController() : null;
        prefetchController = ctrl;
        prefetchedPromise = postNextOnly(ctrl ? ctrl.signal : null).then(function (body) {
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
    }

    function remindOpenSource(form) {
        if (!form || !form.querySelector) {
            return;
        }
        form.querySelectorAll("input[name='pick']").forEach(function (radio) {
            radio.checked = false;
        });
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
        } else {
            fail(form, SOURCE_REMINDER, null);
        }
        var openBtn = form.querySelector("[data-testid='fg-open']");
        if (openBtn) {
            if (sourcePulseTimer) {
                clearTimeout(sourcePulseTimer);
            }
            openBtn.classList.remove("fg-open-pulse");
            void openBtn.offsetWidth;
            openBtn.classList.add("fg-open-pulse");
            sourcePulseTimer = setTimeout(function () {
                openBtn.classList.remove("fg-open-pulse");
                sourcePulseTimer = null;
            }, 1400);
            if (typeof openBtn.scrollIntoView === "function") {
                var rect = openBtn.getBoundingClientRect();
                if (rect.top < 0 || rect.bottom > window.innerHeight) {
                    openBtn.scrollIntoView({ block: "nearest", behavior: "smooth" });
                }
            }
        }
    }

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
                var lbl = btn.querySelector("[data-flag-fact-label]");
                if (lbl) {
                    lbl.textContent = "Flagged for review";
                }
            }
        });
    }

    function syncBackButton() {
        if (backBtn) {
            backBtn.disabled = sessionHistory.length === 0;
        }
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

    function renderPreviousCard(idx) {
        if (!previousBody || !sessionHistory.length) {
            return;
        }
        var clamped = Math.max(0, Math.min(sessionHistory.length - 1, idx));
        previousIndex = clamped;
        var entry = sessionHistory[clamped];
        previousBody.innerHTML = entry.html;
        // Read-only review: strip the live Next submit form while keeping Open source and Flag fact live
        previousBody.querySelectorAll("form[data-fg='next']").forEach(function (nextForm) {
            if (nextForm.parentNode) {
                nextForm.parentNode.removeChild(nextForm);
            }
        });
        applyFlaggedStateIn(previousBody);
        if (previousPager) {
            previousPager.hidden = sessionHistory.length <= 1;
        }
        if (previousPos) {
            previousPos.textContent = String(clamped + 1) + " of " + String(sessionHistory.length);
        }
        if (previousOlder) {
            previousOlder.disabled = clamped <= 0;
        }
        if (previousNewer) {
            previousNewer.disabled = clamped >= sessionHistory.length - 1;
        }
    }

    function closePreviousDialog() {
        if (!previousDialog) {
            return;
        }
        if (typeof previousDialog.close === "function") {
            if (previousDialog.open) {
                previousDialog.close();
            }
        } else {
            previousDialog.removeAttribute("open");
        }
    }

    function openPreviousDialog() {
        if (!previousDialog || !sessionHistory.length) {
            return;
        }
        var targetIdx = sessionHistory.length - 1;
        var currentRes = card.querySelector("[data-testid='fg-result']");
        if (currentRes && sessionHistory.length > 1) {
            var curId = String(currentRes.getAttribute("data-fg-row-id") || "");
            if (curId && sessionHistory[targetIdx].rowId === curId) {
                targetIdx = sessionHistory.length - 2;
            }
        }
        renderPreviousCard(targetIdx);
        if (typeof previousDialog.showModal === "function") {
            if (!previousDialog.open) {
                previousDialog.showModal();
            }
        } else {
            previousDialog.setAttribute("open", "");
        }
    }

    function show(body) {
        if (body.card !== undefined) {
            card.innerHTML = body.card;
            applyFlaggedStateIn(card);
            recordSessionResult(body.card);
            shownAt = Date.now();
            readyAt = performance.now() + MASH_GUARD_MS;
            if (stage && stage.scrollTop > 0) {
                stage.scrollTop = 0;
            } else if (card.getBoundingClientRect().top < 0) {
                card.scrollIntoView({ block: "start" });
            }
            if (card.querySelector("[data-fg='next']")) {
                prefetchNext();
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
            } else if (typeof body.points === "number" && body.points > 0) {
                window.GameConfetti.celebrateForPoints({ points: body.points });
            }
        }
        if (body.events && body.events.length) {
            showEvents(body.events);
        }
    }

    function consumeNext(form) {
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
            setFormSpin(form, true);
            if (window.setTabLoading) {
                window.setTabLoading(true);
            }
            card.setAttribute("aria-busy", "true");
            if (form && form.setAttribute) {
                form.setAttribute("aria-busy", "true");
            }
            pending.then(function (result) {
                busy = false;
                setFormSpin(form, false);
                if (window.setTabLoading) {
                    window.setTabLoading(false);
                }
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
                    sendNextOnly(form);
                }
            });
            return;
        }
        sendNextOnly(form);
    }

    function sendNextOnly(form) {
        if (busy || !nextUrl) {
            return;
        }
        busy = true;
        setFormSpin(form, true);
        if (window.setTabLoading) {
            window.setTabLoading(true);
        }
        card.setAttribute("aria-busy", "true");
        if (form && form.setAttribute) {
            form.setAttribute("aria-busy", "true");
        }
        function retry() {
            sendNextOnly(form);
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
            setFormSpin(form, false);
            if (window.setTabLoading) {
                window.setTabLoading(false);
            }
            card.removeAttribute("aria-busy");
            if (form && form.removeAttribute) {
                form.removeAttribute("aria-busy");
            }
        });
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

    function fail(form, message, retryFn) {
        var text = message || "Could not reach the server. Please try again.";
        var box = (form && form.querySelector ? form.querySelector(".fg-error") : null) || card.querySelector(".fg-error");
        if (box) {
            box.textContent = "";
            var msg = document.createElement("span");
            msg.textContent = text;
            box.appendChild(msg);
            if (retryFn) {
                var wrap = document.createElement("div");
                wrap.className = "fg-retry-wrap";
                wrap.appendChild(makeRetryButton(retryFn));
                box.appendChild(wrap);
            }
            box.hidden = false;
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

    function send(form, extra, done) {
        if (busy) {
            return;
        }
        busy = true;
        setFormSpin(form, true);
        if (window.setTabLoading) {
            window.setTabLoading(true);
        }
        card.setAttribute("aria-busy", "true");
        if (form && form.setAttribute) {
            form.setAttribute("aria-busy", "true");
        }
        function retry() {
            send(form, extra, done);
        }
        post(form, extra).then(function (body) {
            if (body.ok) {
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
            setFormSpin(form, false);
            if (window.setTabLoading) {
                window.setTabLoading(false);
            }
            card.removeAttribute("aria-busy");
            if (form && form.removeAttribute) {
                form.removeAttribute("aria-busy");
            }
        });
    }

    var KEYS = {
        up: ["ArrowUp", "w"],
        down: ["ArrowDown", "s"],
        next: ["Enter", " "],
        skip: ["Backspace", "Delete", "End", "x"],
        open: ["o"],
        back: ["b"],
    };

    function isKey(name, key) {
        return KEYS[name].indexOf(key) !== -1;
    }

    function selectRadio(radio) {
        if (!radio) {
            return;
        }
        radio.checked = true;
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
                send(stateForm, { focus: "", group: "" }, show);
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
        if (kind === "answer") {
            var extra = { seconds: String(Math.round((Date.now() - shownAt) / 1000)) };
            var by = event.submitter || pressed;
            var isSkipSubmit = Boolean(by && by.name === "pick" && (by.value === "skip" || by.value === "no_access"));
            if (!isSkipSubmit && needsSourceOpen(form)) {
                remindOpenSource(form);
                pressed = null;
                return;
            }
            if (by && by.name) {
                extra[by.name] = by.value;   // Skip
            } else if (!form.querySelector("input[name='pick']:checked")) {
                return;
            }
            clearPrefetch();
            send(form, extra, show);
        } else if (kind === "next") {
            consumeNext(form);
        } else {
            clearPrefetch();
            send(form, {}, show);
        }
        pressed = null;
    });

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
        if (document.querySelector("dialog[open]")) {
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
            if (sessionHistory.length > 0) {
                event.preventDefault();
                if (!event.repeat) {
                    openPreviousDialog();
                }
            }
            return;
        }
        var answerForm = card.querySelector("form[data-fg='answer']");
        if (answerForm) {
            if (/^[1-5]$/.test(key)) {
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
            if (isKey("up", key)) {
                event.preventDefault();
                if (needsSourceOpen(answerForm)) {
                    remindOpenSource(answerForm);
                    return;
                }
                stepPick(answerForm, -1);
                return;
            }
            if (isKey("down", key)) {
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
                    send(answerForm, { seconds: String(Math.round((Date.now() - shownAt) / 1000)), pick: "skip" }, show);
                    pressed = null;
                }
                return;
            }
            if (isKey("next", key)) {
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
                        send(answerForm, { seconds: String(Math.round((Date.now() - shownAt) / 1000)) }, show);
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
        var nextBtn = card.querySelector("[data-testid='fg-next']");
        if (nextBtn && isKey("next", key) && !isInteractive(target)) {
            event.preventDefault();
            if (event.repeat || performance.now() < readyAt) {
                return;
            }
            var nextForm = nextBtn.form || card.querySelector("form[data-fg='next']");
            consumeNext(nextForm);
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
                    placeholder.textContent = "All taxa (" + rank + ")";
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

    // Session Back review modal & cross-view flag sync
    if (backBtn && previousDialog) {
        backBtn.addEventListener("click", function () {
            openPreviousDialog();
        });
        if (previousClose) {
            previousClose.addEventListener("click", closePreviousDialog);
        }
        if (previousDone) {
            previousDone.addEventListener("click", closePreviousDialog);
        }
        if (previousOlder) {
            previousOlder.addEventListener("click", function () {
                if (previousIndex > 0) {
                    renderPreviousCard(previousIndex - 1);
                }
            });
        }
        if (previousNewer) {
            previousNewer.addEventListener("click", function () {
                if (previousIndex < sessionHistory.length - 1) {
                    renderPreviousCard(previousIndex + 1);
                }
            });
        }
        previousDialog.addEventListener("click", function (event) {
            if (event.target === previousDialog) {
                closePreviousDialog();
            }
        });
    }

    document.addEventListener("flagfact:submitted", function (event) {
        var detail = event && event.detail ? event.detail : null;
        if (!detail || !detail.rowId) {
            return;
        }
        flaggedRowIds[String(detail.rowId)] = true;
        applyFlaggedStateIn(card);
        applyFlaggedStateIn(reading);
        applyFlaggedStateIn(previousBody);
    });

    // The first statement: already server-rendered on GET, or fetched if not preloaded
    if (card.getAttribute("data-fg-preloaded") === "1" && card.querySelector(".fg-card")) {
        shownAt = Date.now();
        readyAt = performance.now() + MASH_GUARD_MS;
    } else if (nextUrl) {
        sendNextOnly(stateForm);
    }
})();
