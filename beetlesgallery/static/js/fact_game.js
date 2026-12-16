// Check the Source, the reading game (templates/beetles/fact_game.html). The server keeps each statement; this only
// asks for the next one, posts the answer, and shows the card that comes back. A card is HTML the server rendered.
(function () {
    "use strict";
    var root = document.getElementById("fact-game");
    var card = document.getElementById("fg-card");
    if (!root || !card) {
        return;
    }
    var reading = document.getElementById("fg-reading");
    var toasts = document.getElementById("fg-toasts");
    var shownAt = Date.now();
    var pressed = null;   // the button that sent a form, where the browser does not say (event.submitter)
    var busy = false;

    function post(form, extra) {
        var data = new FormData(form);
        Object.keys(extra || {}).forEach(function (name) {
            data.set(name, extra[name]);
        });
        return fetch(form.action, { method: "POST", body: data, credentials: "same-origin" }).then(function (response) {
            return response.json().then(function (body) {
                body.ok = response.ok;
                body.status = response.status;
                return body;
            });
        });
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
        });
    }

    function show(body) {
        if (body.card !== undefined) {
            card.innerHTML = body.card;
            shownAt = Date.now();
            if (card.getBoundingClientRect().top < 0) {
                card.scrollIntoView({ block: "start" });
            }
        }
        if (body.reading !== undefined && reading) {
            reading.innerHTML = body.reading;
        }
        if (body.events && body.events.length) {
            showEvents(body.events);
        }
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
            if (form && form.removeAttribute) {
                form.removeAttribute("aria-busy");
            }
        });
    }

    function selectPick(form, value) {
        var radio = form.querySelector("input[name='pick'][value='" + value + "']");
        if (!radio) {
            return;
        }
        radio.checked = true;
        radio.dispatchEvent(new Event("change", { bubbles: true }));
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

    root.addEventListener("click", function (event) {
        var modeBtn = event.target.closest ? event.target.closest("[data-fg-mode]") : null;
        if (modeBtn) {
            event.preventDefault();
            var modeKey = modeBtn.getAttribute("data-fg-mode");
            var unlocked = modeBtn.getAttribute("data-unlocked") === "1";
            var lockMsg = modeBtn.getAttribute("data-lock") || "";
            if (!unlocked) {
                showToast({ kind: "lock", title: "Locked", text: lockMsg, icon: "fi-rr-lock" }, 0);
                return;
            }
            var playUrl = root.getAttribute("data-play-url") || "";
            var prefsEndpoint = root.getAttribute("data-prefs-url") || "";
            var canChoose = modeBtn.getAttribute("data-choose") === "1" || modeKey === "both";
            if (!canChoose) {
                goSameOrigin(playUrl);
                return;
            }
            var tokenInput = root.querySelector("form[data-fg='focus'] input[name='csrfmiddlewaretoken']");
            var token = tokenInput ? tokenInput.value : "";
            fetch(prefsEndpoint, {
                method: "POST",
                credentials: "same-origin",
                headers: { "Content-Type": "application/json", "X-CSRFToken": token },
                body: JSON.stringify({ play_mode: modeKey }),
            }).then(function () {
                goSameOrigin(playUrl);
            }).catch(function () {
                goSameOrigin(playUrl);
            });
            return;
        }
        var clearBtn = event.target.closest ? event.target.closest("[data-fg='clear-focus']") : null;
        if (clearBtn) {
            event.preventDefault();
            var focusForm = root.querySelector("form[data-fg='focus']");
            var groupSel = document.getElementById("fg-group");
            if (groupSel) {
                groupSel.value = "";
            }
            if (focusForm) {
                send(focusForm, { group: "" }, show);
            }
            return;
        }
        var button = event.target.closest ? event.target.closest("button[type='submit']") : null;
        pressed = button || null;
    });

    root.addEventListener("change", function (event) {
        var target = event.target;
        if (target.name === "pick" && target.form) {
            var answer = target.form.querySelector("[data-testid='fg-answer']");
            if (answer) {
                answer.disabled = false;
            }
            var other = target.form.querySelector("[data-fg='else']");   // "it says something else": what, then?
            if (other) {
                other.hidden = target.value !== "no";
            }
        }
        if (target.id === "fg-focus" || target.id === "fg-group") {
            send(target.form, {}, show);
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
            if (by && by.name) {
                extra[by.name] = by.value;   // Skip, or the source does not open
            } else if (!form.querySelector("input[name='pick']:checked")) {
                return;
            }
            send(form, extra, show);
        } else if (kind === "flag") {
            send(form, {}, function (body) {
                var box = form.closest("[data-fg='flag-box']");
                if (box) {
                    box.innerHTML = body.flag;
                }
            });
        } else {
            send(form, {}, show);
        }
        pressed = null;
    });

    document.addEventListener("keydown", function (event) {
        var focusDialog = document.getElementById("fg-focus-dialog");
        if (focusDialog && focusDialog.open) {
            return;
        }
        if (busy || event.ctrlKey || event.metaKey || event.altKey) {
            return;
        }
        var target = event.target;
        var answerForm = card.querySelector("form[data-fg='answer']");
        if (answerForm) {
            if (isTyping(target)) {
                return;
            }
            var key = event.key.toLowerCase();
            if (key === "1" || key === "y") {
                event.preventDefault();
                selectPick(answerForm, "yes");
            } else if (key === "2" || key === "n") {
                event.preventDefault();
                selectPick(answerForm, "no");
            } else if (key === "3" || key === "m") {
                event.preventDefault();
                selectPick(answerForm, "absent");
            } else if (key === "s") {
                var skipBtn = answerForm.querySelector("[data-testid='fg-skip']");
                if (skipBtn) {
                    event.preventDefault();
                    pressed = skipBtn;
                    send(answerForm, { seconds: String(Math.round((Date.now() - shownAt) / 1000)), pick: "skip" }, show);
                    pressed = null;
                }
            } else if (event.key === "Enter") {
                if ((!isInteractive(target) || (target.tagName === "INPUT" && target.type === "radio")) &&
                        answerForm.querySelector("input[name='pick']:checked")) {
                    event.preventDefault();
                    send(answerForm, { seconds: String(Math.round((Date.now() - shownAt) / 1000)) }, show);
                }
            }
            return;
        }
        var nextBtn = card.querySelector("[data-testid='fg-next']");
        if (nextBtn && (event.key === "Enter" || event.key === " ") && !isInteractive(target)) {
            event.preventDefault();
            var nextForm = nextBtn.form || card.querySelector("form[data-fg='next']");
            if (nextForm) {
                send(nextForm, {}, show);
            }
        }
    });

    // Taxon focus modal: shares GamePreference focus with beetle games via /game/prefs/ and /game/taxa/
    var pickBtn = document.getElementById("fg-pick-focus");
    var focusDialog = document.getElementById("fg-focus-dialog");
    if (pickBtn && focusDialog) {
        var ranksDataEl = document.getElementById("fg-focus-ranks-data");
        var activeDataEl = document.getElementById("fg-active-focus-data");
        var focusRanks = [];
        try { focusRanks = ranksDataEl ? JSON.parse(ranksDataEl.textContent) : []; } catch (e) { focusRanks = []; }
        var activeFocus = null;
        try { activeFocus = activeDataEl ? JSON.parse(activeDataEl.textContent) : null; } catch (e) { activeFocus = null; }

        var ranksBox = document.getElementById("fg-focus-ranks");
        var taxonSelect = document.getElementById("fg-focus-taxon");
        var focusErr = document.getElementById("fg-focus-error");
        var applyBtn = document.getElementById("fg-focus-apply");
        var clearBtn = document.getElementById("fg-focus-clear");
        var closeBtn = document.getElementById("fg-focus-close");
        var taxaUrl = root.getAttribute("data-taxa-url") || "";
        var prefsUrl = root.getAttribute("data-prefs-url") || "";
        var chosenRank = "";

        function showFocusError(msg) {
            if (!focusErr) return;
            focusErr.textContent = msg || "";
            focusErr.hidden = !msg;
        }

        function csrfToken() {
            var inp = root.querySelector("form[data-fg='focus'] input[name='csrfmiddlewaretoken']");
            return inp ? inp.value : "";
        }

        function currentGroupState() {
            var sel = document.getElementById("fg-group");
            var raw = sel ? sel.value : "";
            if (raw && raw.indexOf(":") > 0) {
                var idx = raw.indexOf(":");
                return { rank: raw.slice(0, idx), value: raw.slice(idx + 1) };
            }
            return activeFocus;
        }

        function loadTaxa(rank, selected) {
            taxonSelect.innerHTML = "";
            taxonSelect.disabled = true;
            applyBtn.disabled = true;
            showFocusError("");
            if (!rank || !taxaUrl) {
                return;
            }
            fetch(taxaUrl + "?rank=" + encodeURIComponent(rank), { credentials: "same-origin" })
                .then(function (r) { return r.json(); })
                .then(function (data) {
                    var placeholder = document.createElement("option");
                    placeholder.value = "";
                    placeholder.textContent = "Choose a " + rank + "\u2026";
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
                    applyBtn.disabled = !taxonSelect.value;
                })
                .catch(function () {
                    showFocusError("Could not load taxa list. Please try again.");
                });
        }

        function renderRanks() {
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

        function syncGroupSelect(rank, value) {
            var sel = document.getElementById("fg-group");
            if (!sel) return;
            if (!rank || !value) {
                sel.value = "";
                activeFocus = null;
                return;
            }
            var subject = rank + ":" + value;
            var label = value + " (" + rank + ")";
            var exists = false;
            for (var i = 0; i < sel.options.length; i++) {
                if (sel.options[i].value === subject) {
                    exists = true;
                    break;
                }
            }
            if (!exists) {
                var opt = document.createElement("option");
                opt.value = subject;
                opt.textContent = label;
                sel.insertBefore(opt, sel.options[1] || null);
            }
            sel.value = subject;
            activeFocus = { rank: rank, value: value };
        }

        function saveFocusPref(payload) {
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
                    syncGroupSelect(f.rank, f.value);
                } else {
                    syncGroupSelect("", "");
                }
                focusDialog.close();
                var focusForm = root.querySelector("form[data-fg='focus']");
                if (focusForm) {
                    send(focusForm, { group: f && f.rank && f.value ? f.rank + ":" + f.value : "" }, show);
                }
            }).catch(function () {
                showFocusError("Could not reach the server. Please try again.");
            }).then(function () {
                clearBtn.disabled = false;
                applyBtn.disabled = !taxonSelect.value;
            });
        }

        pickBtn.addEventListener("click", function () {
            var cur = currentGroupState();
            var unlockedRanks = focusRanks.filter(function (r) { return r.unlocked; }).map(function (r) { return r.rank; });
            chosenRank = (cur && unlockedRanks.indexOf(cur.rank) !== -1) ? cur.rank : (unlockedRanks[0] || "");
            renderRanks();
            loadTaxa(chosenRank, cur && cur.rank === chosenRank ? cur.value : "");
            if (typeof focusDialog.showModal === "function") {
                focusDialog.showModal();
            } else {
                focusDialog.setAttribute("open", "");
            }
        });
        taxonSelect.addEventListener("change", function () {
            applyBtn.disabled = !taxonSelect.value;
        });
        applyBtn.addEventListener("click", function () {
            if (!chosenRank || !taxonSelect.value) return;
            saveFocusPref({ focus_rank: chosenRank, focus_value: taxonSelect.value });
        });
        clearBtn.addEventListener("click", function () {
            saveFocusPref({ focus_rank: "" });
        });
        if (closeBtn) {
            closeBtn.addEventListener("click", function () { focusDialog.close(); });
        }
        focusDialog.addEventListener("click", function (event) {
            if (event.target === focusDialog) {
                focusDialog.close();
            }
        });
    }

    // The first statement: the one this player was handed before, or a new one
    var focus = root.querySelector("form[data-fg='focus']");
    if (focus) {
        send(focus, {}, show);
    }
})();
