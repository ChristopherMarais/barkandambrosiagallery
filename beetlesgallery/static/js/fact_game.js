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

    root.addEventListener("click", function (event) {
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

    // The first statement: the one this player was handed before, or a new one
    var focus = root.querySelector("form[data-fg='focus']");
    if (focus) {
        send(focus, {}, show);
    }
})();
