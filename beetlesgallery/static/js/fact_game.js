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
                return body;
            });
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
    }

    function fail(form, message) {
        var box = form.querySelector(".fg-error") || card.querySelector(".fg-error");
        if (box) {
            box.textContent = message || "That did not work. Please try again.";
            box.hidden = false;
        } else {
            card.textContent = message || "That did not work. Please load the page again.";
        }
    }

    function send(form, extra, done) {
        if (busy) {
            return;
        }
        busy = true;
        form.setAttribute("aria-busy", "true");
        post(form, extra).then(function (body) {
            if (body.ok) {
                done(body);
            } else {
                fail(form, body.error);
            }
        }).catch(function () {
            fail(form);
        }).then(function () {
            busy = false;
            form.removeAttribute("aria-busy");
        });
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

    // The first statement: the one this player was handed before, or a new one
    var focus = root.querySelector("form[data-fg='focus']");
    if (focus) {
        send(focus, {}, show);
    }
})();
