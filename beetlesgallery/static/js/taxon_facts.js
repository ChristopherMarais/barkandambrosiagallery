// The facts on the species and group pages and in the taxonomy browser (includes/taxon_facts.html).
// One listener on the document, so it also works for facts that are loaded later.
(function () {
  "use strict";
  var latest = 0;

  function dialog() {
    var box = document.getElementById("fact-dialog");
    if (box) return box;
    box = document.createElement("dialog");
    box.id = "fact-dialog";
    box.setAttribute("aria-label", "One fact and its sources");
    box.innerHTML = '<div class="kg-dialog-inner kg"><button type="button" class="kg-close" aria-label="Close">×</button>' +
      '<div class="kg-dialog-body"></div></div>';
    document.body.appendChild(box);
    box.querySelector(".kg-close").addEventListener("click", function () { box.close(); });
    box.addEventListener("click", function (e) { if (e.target === box) box.close(); });   // outside the box
    return box;
  }

  function openFact(id) {
    var box = dialog(), body = box.querySelector(".kg-dialog-body"), mine = ++latest;
    body.innerHTML = '<p class="kg-note animate-pulse">Loading…</p>';
    if (!box.open) box.showModal();
    fetch("/taxonomy/facts/" + encodeURIComponent(id) + "/")
      .then(function (res) { if (!res.ok) throw new Error(res.status); return res.text(); })
      .then(function (html) {
        if (mine !== latest) return;   // another fact was opened meanwhile
        body.innerHTML = html;
        box.querySelector(".kg-dialog-inner").scrollTop = 0;
        box.scrollTop = 0;
      })
      .catch(function () {
        if (mine === latest) body.innerHTML = '<p class="kg-note">This fact could not be loaded. Please try again.</p>';
      });
  }

  document.addEventListener("click", function (e) {
    var fact = e.target.closest("[data-fact]");
    if (fact) { openFact(fact.dataset.fact); return; }
    var all = e.target.closest("[data-kg-all]");
    if (all) {
      all.previousElementSibling.querySelectorAll(":scope > [hidden]").forEach(function (one) { one.hidden = false; });
      all.remove();
    }
  });

  // For the taxonomy browser: put the facts of a species, or the whole panel of a group, into an element.
  window.loadTaxonFacts = function (element, url) {
    fetch(url + "?panel=1")
      .then(function (res) { if (!res.ok) throw new Error(res.status); return res.text(); })
      .then(function (html) { if (element.isConnected) element.innerHTML = html; })
      .catch(function () {
        if (element.isConnected) element.innerHTML = '<p class="kg-note">The facts could not be loaded.</p>';
      });
  };
})();
