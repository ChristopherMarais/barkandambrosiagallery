// The facts on the species and group pages and in the taxonomy browser (includes/taxon_facts.html): opening one with its
// sources, votes and comments, and going to the next. One listener on the document, so it also works for facts that are
// loaded later.
(function () {
  "use strict";
  var latest = 0, at = -1, current = "", outdated = false;

  function dialog() {
    var box = document.getElementById("fact-dialog");
    if (box) return box;
    box = document.createElement("dialog");
    box.id = "fact-dialog";
    box.setAttribute("aria-label", "One fact and its sources");
    box.innerHTML = '<div class="kg-dialog-inner kg"><button type="button" class="kg-close" aria-label="Close">×</button>' +
      '<div class="kg-dialog-body"></div></div>' +
      '<div class="kg-nav"><button type="button" data-kg-step="-1">‹ Previous</button><span></span>' +
      '<button type="button" data-kg-step="1">Next ›</button></div>';
    document.body.appendChild(box);
    box.querySelector(".kg-close").addEventListener("click", function () { box.close(); });
    box.addEventListener("close", function () { if (outdated) showAgain(); });
    box.addEventListener("click", function (e) { if (e.target === box) box.close(); });   // outside the box
    return box;
  }

  // The facts of the page in the order they are listed, each once
  function factsOnPage() {
    var seen = {}, ids = [];
    document.querySelectorAll("[data-fact]").forEach(function (el) {
      if (!el.closest("#fact-dialog, .kg-glance") && !seen[el.dataset.fact]) { seen[el.dataset.fact] = true; ids.push(el.dataset.fact); }
    });
    return ids;
  }

  // Once the box is closed after a change: the lists behind it as they are now
  function showAgain() {
    outdated = false;
    var panel = document.querySelector("[data-kg-url]");
    if (panel) window.loadTaxonFacts(panel, panel.dataset.kgUrl); else location.reload();
  }

  function showPlace(id) {
    var ids = factsOnPage(), found = ids.indexOf(id), nav = dialog().querySelector(".kg-nav");
    current = id;
    if (found !== -1) at = found;   // a fact opened from inside the box may not be on this page: stay where we were
    nav.hidden = ids.length < 2;
    nav.querySelector("span").textContent = found === -1 ? "" : (found + 1) + " of " + ids.length;
    nav.querySelector('[data-kg-step="-1"]').disabled = at <= 0;
    nav.querySelector('[data-kg-step="1"]').disabled = at >= ids.length - 1;
  }

  function read(res) {
    // A page asking to sign in again would otherwise be shown inside the box
    if (res.redirected || !(res.ok || res.status === 400 || res.status === 403)) throw new Error(res.status);
    return res.text().then(function (html) {
      // 403: only the short answer made for the box (includes/fact_needs_access.html), never a whole page
      if (res.status === 403 && html.indexOf("data-kg-refused") === -1) throw new Error(403);
      return html;
    });
  }

  // On an editor's Edit side (data-kg-edit on the page) the box has the forms to update a fact too: the server is told
  function inMode(url) {
    return document.querySelector("[data-kg-edit]") ? url + (url.indexOf("?") === -1 ? "?" : "&") + "edit=1" : url;
  }

  function parse(html) {
    var box = document.createElement("template");
    box.innerHTML = html;
    if (box.content.querySelector("[data-kg-changed]")) outdated = true;
    var tally = box.content.querySelector("[data-kg-tally]");
    if (tally) showVotes(tally.dataset.kgTally, tally.content.firstElementChild);
    return box.content;
  }

  function fill(body, content) {
    body.replaceChildren(content);
    body.inert = false;
    body.querySelectorAll(".kg-comment-text a").forEach(function (a) { a.target = "_blank"; a.rel = "noopener nofollow"; });
  }

  // Put the votes beside the fact wherever the page lists it
  function showVotes(id, tally) {
    document.querySelectorAll("[data-fact]").forEach(function (el) {
      if (el.dataset.fact !== id || el.closest("#fact-dialog, .kg-glance")) return;
      var old = el.querySelector(".kg-tally");
      if (old) old.remove();
      if (tally && tally.childElementCount) {
        var works = el.querySelector(".kg-works");
        if (works) works.prepend(tally.cloneNode(true)); else el.append(tally.cloneNode(true));
      }
    });
  }

  function openFact(id, every) {
    load("/taxonomy/facts/" + encodeURIComponent(id) + "/" + (every ? "?all=1" : ""), id, every);
  }

  // Anything the box can show: a fact (id), or the form for a new one (no id, so no previous and next)
  function load(url, id, stay) {
    var box = dialog(), body = box.querySelector(".kg-dialog-body"), mine = ++latest;
    body.inert = true;   // the fact that is still shown must not take a vote meant for the next one
    if (!box.open) { body.innerHTML = '<div class="inline-flex items-center gap-2 py-2 text-sm text-gray-600"><span class="loading-spinner loading-spinner-sm" aria-hidden="true"></span><span>Loading</span></div>'; box.showModal(); }
    if (id) showPlace(id); else { current = ""; box.querySelector(".kg-nav").hidden = true; }
    fetch(inMode(url)).then(read)
      .then(function (html) {
        if (mine !== latest) return;   // another fact was opened meanwhile
        fill(body, parse(html));
        if (!stay) box.querySelector(".kg-dialog-inner").scrollTop = 0;
      })
      .catch(function () {
        if (mine !== latest) return;
        body.inert = false;
        body.innerHTML = '<p class="kg-note">This could not be loaded. Please try again.</p>';
      });
  }

  document.addEventListener("click", function (e) {
    var fact = e.target.closest("[data-fact]");
    if (fact) { openFact(fact.dataset.fact); return; }
    var step = e.target.closest("[data-kg-step]");
    if (step) { openFact(factsOnPage()[at + Number(step.dataset.kgStep)]); return; }
    var question = e.target.closest("[data-kg-question]");
    if (question) {
      var why = document.getElementById("kg-why");
      why.hidden = !why.hidden;
      question.setAttribute("aria-expanded", String(!why.hidden));
      return;
    }
    var form = e.target.closest("[data-kg-load]");
    if (form) { load(form.dataset.kgLoad, ""); return; }
    var every = e.target.closest("[data-kg-every]");
    if (every) { openFact(every.dataset.kgEvery, true); return; }
    var all = e.target.closest("[data-kg-all]");
    if (all) {
      all.previousElementSibling.querySelectorAll(":scope > [hidden]").forEach(function (one) { one.hidden = false; });
      all.remove();
    }
  });

  // Open/close votes & comments inside the taxonomy browser's group panel without leaving the page
  document.addEventListener("submit", function (e) {
    var groupForm = e.target.closest("form[data-kg-group-open]");
    if (!groupForm) return;
    e.preventDefault();
    var data = new FormData(groupForm);
    if (e.submitter && e.submitter.name) data.append(e.submitter.name, e.submitter.value);
    groupForm.inert = true;
    fetch(groupForm.action, { method: "POST", body: data, credentials: "same-origin" })
      .then(function (res) { if (res.redirected || !res.ok) throw new Error(res.status); showAgain(); })
      .catch(function () {
        groupForm.inert = false;
        var note = groupForm.querySelector(".kg-error") || document.createElement("p");
        note.className = "kg-error";
        note.setAttribute("role", "alert");
        note.textContent = "That was not saved. Please try again, or sign in again.";
        groupForm.append(note);
      });
  });

  // Votes and comments: send the form, then show the fact as it is now
  document.addEventListener("submit", function (e) {
    var form = e.target.closest("[data-kg-form]");
    if (!form) return;
    e.preventDefault();
    var body = form.closest(".kg-dialog-body"), mine = ++latest, data = new FormData(form), id = current;
    if (e.submitter && e.submitter.name) data.append(e.submitter.name, e.submitter.value);
    // Until the answer is there: no second click, and no going on to the next fact
    body.inert = true;
    dialog().querySelectorAll("[data-kg-step]").forEach(function (one) { one.disabled = true; });
    // Text typed in the other box (a comment, while voting) is kept
    var drafts = Array.from(body.querySelectorAll(".kg-why textarea, .kg-comment-form textarea")).filter(function (one) { return one.form !== form && one.value; });
    fetch(inMode(form.action), { method: "POST", body: data }).then(read)
      .then(function (html) {
        var content = parse(html);   // the page's own tally is brought up to date in any case
        if (mine !== latest) return;
        fill(body, content);
        if (id) showPlace(id);
        drafts.forEach(function (one) {
          body.querySelectorAll("textarea").forEach(function (now) { if (now.form.action === one.form.action) now.value = one.value; });
        });
        var error = body.querySelector(".kg-error, .kg-done");
        if (error) error.scrollIntoView({ block: "center" });
      })
      .catch(function () {
        if (mine !== latest) return;
        body.inert = false;
        if (id) showPlace(id);
        var note = form.querySelector(".kg-error") || document.createElement("p");
        note.className = "kg-error";
        note.setAttribute("role", "alert");
        note.textContent = "That was not saved. Please try again, or sign in again.";
        form.append(note);
      });
  });

  // The list of changes: tick them all
  document.addEventListener("change", function (e) {
    if (!e.target.matches("[data-kg-tick-all]")) return;
    document.querySelectorAll('input[name="edit"][type="checkbox"]').forEach(function (one) { one.checked = e.target.checked; });
  });

  // The box above the cards of a genus or tribe: keeps the cards whose name, hosts or countries have every word
  document.addEventListener("input", function (e) {
    var box = e.target.closest("[data-kg-filter]");
    if (!box) return;
    var words = box.value.toLowerCase().split(/\s+/).filter(Boolean), left = 0;
    var section = box.closest("[data-kg-filtered]");
    section.querySelectorAll("[data-find]").forEach(function (card) {
      card.hidden = !words.every(function (word) { return card.dataset.find.includes(word); });
      if (!card.hidden) left++;
    });
    section.querySelector("[data-kg-left]").textContent = left;
    section.querySelector("[data-kg-none]").hidden = left > 0;
  });

  // The search box at the top of a page: suggestions while typing, Enter for the first one
  document.querySelectorAll("[data-kg-search]").forEach(function (form) {
    var input = form.querySelector("input"), list = form.querySelector(".kg-found"), asked = 0, wait;
    function close() { list.hidden = true; }
    input.addEventListener("input", function () {
      clearTimeout(wait);
      var mine = ++asked, words = input.value.trim();
      if (words.length < 2) { close(); return; }
      wait = setTimeout(function () {
        fetch(form.action + "?list=1&q=" + encodeURIComponent(words)).then(read).then(function (html) {
          if (mine !== asked) return;
          list.innerHTML = html;
          list.hidden = false;
        }).catch(function () {});   // Enter still works
      }, 150);
    });
    form.addEventListener("keydown", function (e) {
      if (e.key === "Escape") { close(); input.focus(); return; }
      if (e.key !== "ArrowDown" && e.key !== "ArrowUp" || list.hidden) return;
      var links = Array.from(list.querySelectorAll("a")), to = links.indexOf(document.activeElement) + (e.key === "ArrowDown" ? 1 : -1);
      e.preventDefault();
      (links[to] || (to < 0 ? input : links[links.length - 1])).focus();
    });
    document.addEventListener("click", function (e) { if (!form.contains(e.target)) close(); });
  });

  // A link can open a page at one fact: ...#fact=<its id> (the list of questioned facts does)
  var asked = /^#fact=(.+)/.exec(location.hash);
  if (asked) openFact(decodeURIComponent(asked[1]));
  // On a phone the row of lists on the Updates page scrolls sideways: bring the chosen one into view
  var chosen = document.querySelector('.kg-lists [aria-selected="true"]');
  if (chosen) chosen.scrollIntoView({ block: "nearest", inline: "nearest" });

  // For the taxonomy browser: put the facts of a species, or the whole panel of a group, into an element.
  window.loadTaxonFacts = function (element, url) {
    element.dataset.kgUrl = url;
    fetch(inMode(url + "?panel=1")).then(read)
      .then(function (html) {
        if (!element.isConnected) return;
        element.innerHTML = html;
        if (window.progressiveImages) window.progressiveImages(element);   // its large photos, sharp
      })
      .catch(function () {
        if (element.isConnected) element.innerHTML = '<p class="kg-note">The facts could not be loaded.</p>';
      });
  };
})();
