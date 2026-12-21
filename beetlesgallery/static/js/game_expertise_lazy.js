/* Lazy-load the collapsible Expertise tree panel on Statistics and player profiles. */
(function () {
  var SAFE_PANEL_URL = /^\/game\/(?:expertise\/|players\/\d+\/expertise\/)\?panel=1$/;

  function wireDetails(details) {
    var body = details.querySelector("[data-expertise-body]");
    var url = details.getAttribute("data-expertise-url") || "";
    if (!body || !SAFE_PANEL_URL.test(url)) return;

    var state = "idle"; // idle | loading | loaded

    function showError() {
      var p = document.createElement("p");
      p.className = "text-sm text-gray-600";
      p.textContent = "Could not load the expertise tree. ";
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "underline text-gray-900 hover:text-gray-700 hit-area";
      btn.textContent = "Try again";
      btn.addEventListener("click", function () {
        state = "idle";
        loadPanel();
      });
      p.appendChild(btn);
      body.replaceChildren(p);
    }

    function loadPanel() {
      if (state !== "idle") return;
      state = "loading";
      var spinner = document.createElement("div");
      spinner.className = "flex items-center gap-2 py-4 text-sm text-gray-500";
      var icon = document.createElement("span");
      icon.className = "loading-spinner";
      icon.setAttribute("aria-hidden", "true");
      var label = document.createElement("span");
      label.textContent = "Loading expertise tree\u2026";
      spinner.appendChild(icon);
      spinner.appendChild(label);
      body.replaceChildren(spinner);

      fetch(url, {
        credentials: "same-origin",
        headers: { "X-Requested-With": "XMLHttpRequest" },
      })
        .then(function (resp) {
          if (!resp.ok) throw new Error("HTTP " + resp.status);
          return resp.text();
        })
        .then(function (html) {
          var doc = new DOMParser().parseFromString(html, "text/html");
          var scripts = doc.body.querySelectorAll("script");
          for (var i = 0; i < scripts.length; i += 1) scripts[i].remove();
          body.replaceChildren.apply(body, Array.prototype.slice.call(doc.body.childNodes));
          state = "loaded";
        })
        .catch(function () {
          state = "idle";
          showError();
        });
    }

    details.addEventListener("toggle", function () {
      if (details.open) loadPanel();
    });

    function openFromHash() {
      if (window.location.hash === "#expertise") {
        details.open = true;
        loadPanel();
      }
    }

    openFromHash();
    window.addEventListener("hashchange", openFromHash);
  }

  function init() {
    var nodes = document.querySelectorAll("details[data-expertise-lazy]");
    for (var i = 0; i < nodes.length; i += 1) {
      wireDetails(nodes[i]);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();

