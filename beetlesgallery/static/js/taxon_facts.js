// The facts on the species and group pages and in the taxonomy browser (includes/taxon_facts.html): opening one with its
// sources, flag-for-review controls, and editor tools (with confirmation modal before saving any fact update).
(function () {
  "use strict";
  var latest = 0, outdated = false;
  var pendingConfirm = null;
  var tabLoadCount = 0;

  function beginTabLoad() {
    tabLoadCount++;
    if (tabLoadCount === 1 && window.setTabLoading) window.setTabLoading(true);
  }

  function endTabLoad() {
    tabLoadCount = Math.max(0, tabLoadCount - 1);
    if (tabLoadCount === 0 && window.setTabLoading) window.setTabLoading(false);
  }

  function isEditMode() {
    return Boolean(document.querySelector("[data-kg-edit]"));
  }

  function getCsrfToken(form) {
    if (form && form.querySelector) {
      var formInput = form.querySelector('input[name="csrfmiddlewaretoken"]');
      if (formInput && formInput.value && formInput.value !== "NOTPROVIDED") return formInput.value;
    }
    var holderInput = document.querySelector('#taxonomy-csrf-holder input[name="csrfmiddlewaretoken"]') ||
      document.querySelector('input[name="csrfmiddlewaretoken"]');
    if (holderInput && holderInput.value && holderInput.value !== "NOTPROVIDED") return holderInput.value;
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (meta && meta.content && meta.content !== "NOTPROVIDED") return meta.content;
    var staging = document.cookie.match(/(?:^|;\s*)staging_csrftoken=([^;]+)/);
    if (staging) return decodeURIComponent(staging[1]);
    var m = document.cookie.match(/(?:^|;\s*)(?:staging_)?csrftoken=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : "";
  }

  function encodeFactIdPath(id) {
    return String(id).split("/").map(encodeURIComponent).join("/");
  }

  function syncEditTabs(form) {
    if (!form) return;
    var checked = form.querySelector('input[name="kind"]:checked');
    if (!checked) {
      checked = form.querySelector('input[name="kind"]');
      if (checked) checked.checked = true;
    }
    var kind = checked ? checked.value : "correct";
    form.setAttribute("data-kg-kind", kind);

    form.querySelectorAll("[data-kg-tab]").forEach(function (tab) {
      var active = tab.getAttribute("data-kg-tab") === kind;
      tab.setAttribute("aria-selected", active ? "true" : "false");
      tab.setAttribute("tabindex", active ? "0" : "-1");
      tab.classList.toggle("is-active", active);
    });

    var sourceDetails = form.querySelector("details.kg-source-optional");
    if (sourceDetails) {
      if (kind === "source") {
        sourceDetails.open = true;
      } else if (kind === "correct") {
        var hasSourceVal = Array.prototype.some.call(
          sourceDetails.querySelectorAll('input[name="source"], input[name="citation"], input[name="where"]'),
          function (inp) { return Boolean((inp.value || "").trim()); }
        );
        if (!hasSourceVal && sourceDetails.dataset.kgUserOpened !== "1") {
          sourceDetails.open = false;
        }
      }
    }

    var noteInput = form.querySelector("[data-kg-note-input]");
    if (noteInput) {
      var ph = noteInput.getAttribute("data-placeholder-" + kind);
      if (ph != null) noteInput.placeholder = ph;
    }
  }

  function initEditTabs(root) {
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll("[data-kg-edit-form]").forEach(syncEditTabs);
    initSourceLookups(root);
  }

  function initSourceLookups(root) {
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll("[data-kg-source-lookup]").forEach(function (wrap) {
      if (wrap.dataset.kgLookupBound === "1") return;
      wrap.dataset.kgLookupBound = "1";
      var baseUrl = wrap.getAttribute("data-sources-url") || "";
      var input = wrap.querySelector("[data-kg-source-search]");
      var listEl = wrap.querySelector("[data-kg-source-results]");
      var pickedEl = wrap.querySelector("[data-kg-source-picked]");
      if (!baseUrl || !input || !listEl) return;

      var timer = null;
      var seq = 0;

      function hideResults() {
        listEl.hidden = true;
        listEl.replaceChildren();
      }

      function renderSources(items) {
        listEl.replaceChildren();
        if (!items || !items.length) {
          var empty = document.createElement("div");
          empty.className = "kg-source-empty";
          empty.textContent = "No matching publications in our list. Enter the DOI/URL and citation below.";
          listEl.appendChild(empty);
          listEl.hidden = false;
          return;
        }
        items.forEach(function (src) {
          var btn = document.createElement("button");
          btn.type = "button";
          btn.className = "kg-source-option";
          btn.setAttribute("role", "option");
          var title = document.createElement("span");
          title.className = "kg-source-option-citation";
          title.textContent = src.citation || src.doi || src.url || src.source_id;
          btn.appendChild(title);
          if (src.doi || src.url) {
            var meta = document.createElement("span");
            meta.className = "kg-source-option-meta";
            meta.textContent = src.doi ? ("DOI: " + src.doi) : src.url;
            btn.appendChild(meta);
          }
          btn.addEventListener("click", function () {
            var form = wrap.closest("form");
            if (form) {
              var srcInput = form.querySelector('input[name="source"]');
              var citInput = form.querySelector('input[name="citation"]');
              if (srcInput) srcInput.value = src.doi || src.url || "";
              if (citInput) citInput.value = src.citation || "";
            }
            input.value = "";
            hideResults();
            if (pickedEl) {
              pickedEl.textContent = "Filled from existing publication.";
              pickedEl.hidden = false;
            }
          });
          listEl.appendChild(btn);
        });
        listEl.hidden = false;
      }

      input.addEventListener("input", function () {
        if (pickedEl) pickedEl.hidden = true;
        var q = (input.value || "").trim();
        if (timer) { clearTimeout(timer); timer = null; }
        if (q.length < 2) {
          hideResults();
          return;
        }
        timer = setTimeout(function () {
          var mySeq = ++seq;
          fetch(baseUrl + encodeURIComponent(q), {
            credentials: "same-origin",
            headers: { "Accept": "application/json", "X-Requested-With": "XMLHttpRequest", "X-Silent-Loading": "1" }
          })
            .then(function (res) {
              if (!res.ok) return null;
              return res.json().catch(function () { return null; });
            })
            .then(function (data) {
              if (mySeq !== seq || !data) return;
              renderSources(data.sources || []);
            })
            .catch(function () {});
        }, 180);
      });

      input.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape") hideResults();
        if (ev.key === "Enter") ev.preventDefault();
      });
    });
  }

  function setDialogHeader(box, title, icon) {
    var heading = box.querySelector("[data-kg-dialog-heading]");
    var iconEl = box.querySelector("[data-kg-dialog-icon]");
    if (heading) heading.textContent = title || (isEditMode() ? "Edit fact" : "Fact details");
    if (iconEl) {
      var safeIcon = /^fi-rr-[a-z0-9-]+$/.test(icon || "") ? icon : (isEditMode() ? "fi-rr-edit" : "fi-rr-document");
      iconEl.className = "fi " + safeIcon + " kg-dialog-icon";
    }
  }

  function dialog() {
    var box = document.getElementById("fact-dialog");
    if (box) return box;
    box = document.createElement("dialog");
    box.id = "fact-dialog";
    box.setAttribute("aria-labelledby", "kg-dialog-title");
    box.innerHTML =
      '<div class="kg-dialog-head">' +
        '<h2 id="kg-dialog-title" class="kg-dialog-title">' +
          '<i class="fi fi-rr-document kg-dialog-icon" data-kg-dialog-icon aria-hidden="true"></i>' +
          '<span data-kg-dialog-heading>Fact details</span>' +
        '</h2>' +
        '<button type="button" class="kg-close hit-area" aria-label="Close" data-kg-close><i class="fi fi-rr-cross text-xs leading-none" aria-hidden="true"></i></button>' +
      '</div>' +
      '<div class="kg-dialog-inner kg"><div class="kg-dialog-body"></div></div>' +
      '<div class="kg-dialog-foot">' +
        '<button type="button" class="btn-secondary" data-kg-close>Close</button>' +
      '</div>';
    document.body.appendChild(box);
    box.querySelectorAll("[data-kg-close]").forEach(function (btn) {
      btn.addEventListener("click", function () { box.close(); });
    });
    box.addEventListener("close", function () { if (outdated) showAgain(); });
    box.addEventListener("click", function (e) { if (e.target === box) box.close(); });   // outside the box
    return box;
  }

  function confirmDialog() {
    var box = document.getElementById("kg-confirm-dialog");
    if (box) return box;
    box = document.createElement("dialog");
    box.id = "kg-confirm-dialog";
    box.setAttribute("data-testid", "kg-confirm-dialog");
    box.setAttribute("aria-labelledby", "kg-confirm-title");
    box.innerHTML =
      '<div class="kg-dialog-head">' +
        '<h3 id="kg-confirm-title" class="kg-dialog-title">Confirm fact update</h3>' +
        '<button type="button" class="kg-close hit-area" aria-label="Close" data-kg-confirm-cancel><i class="fi fi-rr-cross text-xs leading-none" aria-hidden="true"></i></button>' +
      '</div>' +
      '<div class="kg-confirm-inner">' +
        '<p id="kg-confirm-body" class="kg-confirm-body">Are you sure you want to save this change?</p>' +
      '</div>' +
      '<div class="kg-confirm-actions">' +
        '<button type="button" class="btn-secondary" data-kg-confirm-cancel data-testid="kg-confirm-cancel">Cancel</button>' +
        '<button type="button" class="btn-primary" data-kg-confirm-ok data-testid="kg-confirm-ok">Confirm update</button>' +
      '</div>';
    document.body.appendChild(box);
    box.querySelectorAll("[data-kg-confirm-cancel]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        pendingConfirm = null;
        box.close();
      });
    });
    box.querySelector("[data-kg-confirm-ok]").addEventListener("click", function () {
      var cb = pendingConfirm;
      pendingConfirm = null;
      box.close();
      if (cb) cb();
    });
    box.addEventListener("cancel", function () { pendingConfirm = null; });
    box.addEventListener("click", function (e) {
      if (e.target === box) { pendingConfirm = null; box.close(); }
    });
    return box;
  }

  function askConfirm(message, onConfirm, options) {
    var opts = options || {};
    var box = confirmDialog();
    var titleEl = box.querySelector("#kg-confirm-title");
    var bodyEl = box.querySelector("#kg-confirm-body");
    var okBtn = box.querySelector("[data-kg-confirm-ok]");
    if (titleEl) titleEl.textContent = opts.title || "Confirm fact update";
    if (bodyEl) bodyEl.textContent = message || "Are you sure you want to save this change?";
    if (okBtn) {
      okBtn.textContent = opts.okLabel || "Confirm update";
      okBtn.classList.toggle("kg-btn-danger", Boolean(opts.danger));
    }
    pendingConfirm = onConfirm;
    if (!box.open) box.showModal();
    if (okBtn) okBtn.focus();
  }

  // Once the box is closed after a change: the lists behind it as they are now
  function showAgain() {
    outdated = false;
    if (window.taxonomyClientCache) window.taxonomyClientCache.clear();
    var panel = document.querySelector("[data-kg-url]");
    if (panel) window.loadTaxonFacts(panel, panel.dataset.kgUrl); else location.reload();
  }

  function read(res) {
    // A page asking to sign in again would otherwise be shown inside the box
    if (res.redirected) throw new Error("redirect");
    var ct = (res.headers && res.headers.get("content-type")) || "";
    if (ct.indexOf("application/json") !== -1) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        var err = new Error((data && data.error) || String(res.status));
        err.serverMessage = data && data.error ? String(data.error) : "";
        err.csrfFailed = Boolean(data && data.csrf_failed);
        err.status = res.status;
        throw err;
      });
    }
    if (!(res.ok || res.status === 400 || res.status === 403 || res.status === 409)) throw new Error(res.status);
    return res.text().then(function (html) {
      // 403: only the short answer made for the box (includes/fact_needs_access.html), never a whole page
      if (res.status === 403 && html.indexOf("data-kg-refused") === -1) throw new Error(403);
      return html;
    });
  }

  // On an editor's Edit side (data-kg-edit on the page) the box has the forms to update a fact too: the server is told
  function inMode(url) {
    return isEditMode() ? url + (url.indexOf("?") === -1 ? "?" : "&") + "edit=1" : url;
  }

  function parse(html) {
    var box = document.createElement("template");
    box.innerHTML = html;
    if (box.content.querySelector("[data-kg-changed]")) {
      outdated = true;
      if (window.taxonomyClientCache) window.taxonomyClientCache.clear();
    }
    var tally = box.content.querySelector("[data-kg-tally]");
    if (tally) {
      showVotes(tally.dataset.kgTally, tally.content.firstElementChild);
      if (window.taxonomyClientCache) window.taxonomyClientCache.clear();
    }
    var valMeta = box.content.querySelector("[data-kg-validated]");
    if (valMeta) {
      syncFactValidatedUI(
        valMeta.dataset.kgValidated,
        valMeta.dataset.validated === "1",
        valMeta.dataset.title || ""
      );
      if (window.taxonomyClientCache) window.taxonomyClientCache.clear();
    }
    return box.content;
  }

  function fill(body, content) {
    var box = body.closest("#fact-dialog");
    var root = content.firstElementChild;
    if (box && root) {
      setDialogHeader(box, root.getAttribute("data-dialog-title"), root.getAttribute("data-dialog-icon"));
    }
    body.replaceChildren(content);
    body.inert = false;
    initEditTabs(body);
    body.querySelectorAll(".kg-comment-text a").forEach(function (a) { a.target = "_blank"; a.rel = "noopener nofollow"; });
  }

  // Update the Flagged badge and direct flag icon beside the fact wherever the page lists it
  function showVotes(id, tally) {
    var flagged = Boolean(tally && tally.childElementCount);
    document.querySelectorAll("[data-fact]").forEach(function (el) {
      if (el.dataset.fact !== id || el.closest("#fact-dialog, .kg-glance, .kg-map")) return;
      var old = el.querySelector(".kg-tally");
      if (old) old.remove();
      if (flagged) {
        var works = el.querySelector(".kg-works");
        if (works) works.prepend(tally.cloneNode(true)); else el.append(tally.cloneNode(true));
      }
    });
    document.querySelectorAll("[data-fact-flag]").forEach(function (btn) {
      if (btn.dataset.factFlag !== id || btn.closest("#fact-dialog")) return;
      btn.classList.toggle("kg-flag-icon-btn--flagged", flagged);
    });
  }

  // Update inline Validate toggle button and green Validated badge wherever the page lists this fact
  function syncFactValidatedUI(factId, isValidated, title) {
    document.querySelectorAll("[data-fact-validate]").forEach(function (btn) {
      if (btn.dataset.factValidate !== factId) return;
      btn.dataset.validated = isValidated ? "1" : "0";
      btn.setAttribute("aria-pressed", isValidated ? "true" : "false");
      btn.classList.toggle("kg-validate-icon-btn--active", isValidated);
      btn.title = isValidated ? "Validated (click to remove validation)" : "Validate this fact";
      btn.setAttribute("aria-label", isValidated ? "Remove validation" : "Validate fact");
      var labelEl = btn.querySelector(".kg-validate-btn-label");
      if (labelEl) labelEl.textContent = isValidated ? "Validated" : "Validate";
    });
    document.querySelectorAll("[data-fact]").forEach(function (el) {
      if (el.dataset.fact !== factId || el.closest("#fact-dialog, .kg-glance, .kg-map")) return;
      var existing = el.querySelector('[data-testid="fact-validated-badge"]');
      if (isValidated) {
        if (!existing) {
          var badge = document.createElement("span");
          badge.className = "kg-validated-badge";
          badge.setAttribute("data-testid", "fact-validated-badge");
          if (title) badge.title = title;
          var icon = document.createElement("i");
          icon.className = "fi fi-rr-check-circle";
          icon.setAttribute("aria-hidden", "true");
          badge.appendChild(icon);
          badge.appendChild(document.createTextNode(" Validated"));
          var what = el.querySelector(".kg-what");
          if (what) {
            var mark = what.querySelector(".kg-mark");
            if (mark) {
              what.insertBefore(badge, mark);
            } else {
              what.appendChild(document.createTextNode(" "));
              what.appendChild(badge);
            }
          } else {
            var count = el.querySelector(".kg-pill-count");
            if (count && count.parentNode === el) {
              count.insertAdjacentElement("afterend", badge);
            } else {
              el.appendChild(badge);
            }
          }
        } else if (title) {
          existing.title = title;
        }
        var oldTally = el.querySelector(".kg-tally");
        if (oldTally) oldTally.remove();
      } else if (existing) {
        existing.remove();
      }
    });
  }

  function openFact(id, every, openFlag) {
    var params = [];
    if (every) params.push("all=1");
    if (openFlag) params.push("flag=1");
    load("/taxonomy/facts/" + encodeFactIdPath(id) + "/" + (params.length ? "?" + params.join("&") : ""), id, every);
  }

  // Anything the box can show: a fact (id), or the form for a new one (no id)
  function load(url, id, stay) {
    var box = dialog(), body = box.querySelector(".kg-dialog-body"), mine = ++latest;
    body.inert = true;   // the fact that is still shown must not take a click meant for the next one
    var isShared = typeof url === "string" && url.indexOf("/shared/") !== -1;
    setDialogHeader(
      box,
      isShared ? "Fact sources" : (isEditMode() ? (id ? "Edit fact" : "Add a fact") : "Fact details"),
      isShared ? "fi-rr-document" : (isEditMode() ? "fi-rr-edit" : "fi-rr-document")
    );
    if (!box.open) { body.innerHTML = '<div class="inline-flex items-center gap-2 py-2 text-sm text-gray-600"><span class="loading-spinner loading-spinner-sm" aria-hidden="true"></span><span>Loading</span></div>'; box.showModal(); }
    beginTabLoad();
    fetch(inMode(url), {
      credentials: "same-origin",
      headers: { "X-Requested-With": "XMLHttpRequest" }
    }).then(read)
      .then(function (html) {
        if (mine !== latest) return;   // another fact was opened meanwhile
        fill(body, parse(html));
        if (!stay) box.querySelector(".kg-dialog-inner").scrollTop = 0;
      })
      .catch(function (err) {
        if (mine !== latest) return;
        body.inert = false;
        var p = document.createElement("p");
        if (err && err.serverMessage) {
          p.className = "kg-error";
          p.setAttribute("role", "alert");
          p.textContent = err.serverMessage;
        } else {
          p.className = "kg-note";
          p.textContent = "This could not be loaded. Please try again.";
        }
        body.replaceChildren(p);
      })
      .finally(endTabLoad);
  }

  function submitAjaxForm(form, submitter) {
    var body = form.closest(".kg-dialog-body"), mine = ++latest, data = new FormData(form);
    if (submitter && submitter.name) data.append(submitter.name, submitter.value);
    var csrf = getCsrfToken(form);
    if (csrf && !data.get("csrfmiddlewaretoken")) data.append("csrfmiddlewaretoken", csrf);
    var headers = { "X-Requested-With": "XMLHttpRequest" };
    if (csrf) headers["X-CSRFToken"] = csrf;
    // Until the answer is there: no second click
    body.inert = true;
    fetch(inMode(form.action), {
      method: "POST",
      credentials: "same-origin",
      headers: headers,
      body: data
    }).then(read)
      .then(function (html) {
        var content = parse(html);   // the page's own tally is brought up to date in any case
        if (mine !== latest) return;
        fill(body, content);
        var error = body.querySelector(".kg-error, .kg-done, .kg-lock-warning");
        if (error) error.scrollIntoView({ block: "center" });
      })
      .catch(function (err) {
        if (mine !== latest) return;
        body.inert = false;
        var note = form.querySelector(".kg-error") || document.createElement("p");
        note.className = "kg-error";
        note.setAttribute("role", "alert");
        note.textContent = (err && err.serverMessage) || "That was not saved. Please try again, or sign in again.";
        form.append(note);
        note.scrollIntoView({ block: "center" });
      });
  }

  var morphGlossaryCache = null, morphGlossaryPromise = null;
  var pubsReqSeq = 0, pubsSearchTimer = null;
  var pubsState = { dlg: null, url: "", page: 1, totalPages: 1, query: "" };

  function formatCount(n) {
    return typeof window.digitGroupsText === "function" ? window.digitGroupsText(n) : String(n);
  }

  function safeHttpUrl(raw) {
    var text = typeof raw === "string" ? raw.trim() : "";
    if (!/^https?:\/\//i.test(text)) return "";
    try {
      var parsed = new URL(text);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") return parsed.href;
    } catch (err) {
      return "";
    }
    return "";
  }

  function renderPublicationsPayload(dlg, data) {
    var listEl = dlg.querySelector("[data-kg-pubs-list]");
    var loadingEl = dlg.querySelector("[data-kg-pubs-loading]");
    var emptyEl = dlg.querySelector("[data-kg-pubs-empty]");
    var errorEl = dlg.querySelector("[data-kg-pubs-error]");
    var summaryEl = dlg.querySelector("[data-kg-pubs-summary]");
    var statusEl = dlg.querySelector("[data-kg-pubs-status]");
    var prevBtn = dlg.querySelector("[data-kg-pubs-prev]");
    var nextBtn = dlg.querySelector("[data-kg-pubs-next]");
    var bodyEl = dlg.querySelector("[data-kg-pubs-body]");

    var total = Number(data.total || 0);
    var filteredTotal = Number(data.filtered_total || 0);
    var page = Number(data.page || 1);
    var totalPages = Number(data.total_pages || 1);
    var start = Number(data.start || 0);
    var end = Number(data.end || 0);
    var query = String(data.query || "");
    var items = Array.isArray(data.items) ? data.items : [];

    pubsState.page = page;
    pubsState.totalPages = totalPages;
    pubsState.query = query;

    if (loadingEl) loadingEl.hidden = true;
    if (errorEl) errorEl.hidden = true;
    if (bodyEl) bodyEl.removeAttribute("aria-busy");

    if (summaryEl) {
      var noun = total === 1 ? " publication" : " publications";
      if (query) {
        summaryEl.textContent = formatCount(filteredTotal) + " of " + formatCount(total) + noun;
      } else {
        summaryEl.textContent = formatCount(total) + noun;
      }
    }

    if (listEl) {
      if (!items.length) {
        listEl.replaceChildren();
        listEl.hidden = true;
        if (emptyEl) emptyEl.hidden = false;
      } else {
        var frag = document.createDocumentFragment();
        items.forEach(function (item) {
          var li = document.createElement("li");
          var href = safeHttpUrl(item && item.link);
          var citation = (item && item.citation) ? String(item.citation) : href;
          if (href) {
            var a = document.createElement("a");
            a.href = href;
            a.target = "_blank";
            a.rel = "noopener";
            a.appendChild(document.createTextNode(citation + " "));
            var ext = document.createElement("i");
            ext.className = "fi fi-rr-arrow-up-right-from-square kg-pubs-ext-icon";
            ext.setAttribute("aria-hidden", "true");
            a.appendChild(ext);
            li.appendChild(a);
          } else {
            var span = document.createElement("span");
            span.textContent = citation;
            li.appendChild(span);
          }
          var factsCount = Number((item && item.facts) || 0);
          if (factsCount > 0) {
            var meta = document.createElement("small");
            meta.textContent = formatCount(factsCount) + (factsCount === 1 ? " fact" : " facts");
            li.appendChild(meta);
          }
          frag.appendChild(li);
        });
        listEl.replaceChildren(frag);
        listEl.hidden = false;
        if (emptyEl) emptyEl.hidden = true;
      }
    }

    if (statusEl) {
      if (filteredTotal > 0) {
        statusEl.textContent = "Showing " + formatCount(start) + " to " + formatCount(end) + " of " + formatCount(filteredTotal);
      } else {
        statusEl.textContent = query ? "0 matching" : "0 publications";
      }
    }
    if (prevBtn) prevBtn.disabled = page <= 1;
    if (nextBtn) nextBtn.disabled = page >= totalPages;

    if (bodyEl) {
      var reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      if (typeof bodyEl.scrollTo === "function") {
        bodyEl.scrollTo({ top: 0, behavior: reduceMotion ? "auto" : "smooth" });
      } else {
        bodyEl.scrollTop = 0;
      }
    }
  }

  function fetchPublicationsPage(dlg, url, page, query) {
    if (!dlg || !url) return;
    var seq = ++pubsReqSeq;
    var cleanQuery = (query || "").trim();
    pubsState = { dlg: dlg, url: url, page: page, totalPages: pubsState.totalPages || 1, query: cleanQuery };

    var listEl = dlg.querySelector("[data-kg-pubs-list]");
    var loadingEl = dlg.querySelector("[data-kg-pubs-loading]");
    var emptyEl = dlg.querySelector("[data-kg-pubs-empty]");
    var errorEl = dlg.querySelector("[data-kg-pubs-error]");
    var prevBtn = dlg.querySelector("[data-kg-pubs-prev]");
    var nextBtn = dlg.querySelector("[data-kg-pubs-next]");
    var bodyEl = dlg.querySelector("[data-kg-pubs-body]");

    if (loadingEl) loadingEl.hidden = false;
    if (emptyEl) emptyEl.hidden = true;
    if (errorEl) errorEl.hidden = true;
    if (listEl) listEl.hidden = true;
    if (bodyEl) bodyEl.setAttribute("aria-busy", "true");
    if (prevBtn) prevBtn.disabled = true;
    if (nextBtn) nextBtn.disabled = true;

    var sep = url.indexOf("?") === -1 ? "?" : "&";
    var fullUrl = url + sep + "page=" + encodeURIComponent(String(page)) + "&page_size=20";
    if (cleanQuery) fullUrl += "&q=" + encodeURIComponent(cleanQuery);

    beginTabLoad();
    fetch(fullUrl, {
      credentials: "same-origin",
      headers: { "Accept": "application/json", "X-Requested-With": "XMLHttpRequest" }
    })
      .then(function (res) {
        if (res.redirected || !res.ok) throw new Error(String(res.status));
        return res.json();
      })
      .then(function (data) {
        if (seq !== pubsReqSeq || !dlg.isConnected) return;
        renderPublicationsPayload(dlg, data || {});
      })
      .catch(function () {
        if (seq !== pubsReqSeq || !dlg.isConnected) return;
        if (loadingEl) loadingEl.hidden = true;
        if (listEl) listEl.hidden = true;
        if (emptyEl) emptyEl.hidden = true;
        if (errorEl) errorEl.hidden = false;
        if (bodyEl) bodyEl.removeAttribute("aria-busy");
        if (prevBtn) prevBtn.disabled = true;
        if (nextBtn) nextBtn.disabled = true;
      })
      .finally(endTabLoad);
  }

  function closePublicationsDialog(dlg) {
    clearTimeout(pubsSearchTimer);
    pubsReqSeq++;
    if (dlg && dlg.open) dlg.close();
  }

  document.addEventListener("close", function (e) {
    if (e.target && e.target.id === "kg-publications-dialog") {
      clearTimeout(pubsSearchTimer);
      pubsReqSeq++;
    }
  }, true);

  function renderFullMorphGlossary(dlg, payload) {
    if (!dlg || !payload || !Array.isArray(payload.terms)) return;
    var list = dlg.querySelector("[data-kg-morph-all-list]");
    var status = dlg.querySelector("[data-kg-morph-all-status]");
    if (!list || list.dataset.kgLoaded === "1") return;
    var frag = document.createDocumentFragment();
    payload.terms.forEach(function (item) {
      if (!item || !item.term) return;
      var row = document.createElement("div");
      var dt = document.createElement("dt");
      dt.textContent = item.term;
      var dd = document.createElement("dd");
      dd.textContent = item.definition || "";
      row.appendChild(dt);
      row.appendChild(dd);
      frag.appendChild(row);
    });
    list.replaceChildren(frag);
    list.dataset.kgLoaded = "1";
    list.hidden = false;
    if (status) status.hidden = true;
  }

  function filterMorphGlossary(dlg) {
    if (!dlg) return;
    var input = dlg.querySelector("[data-kg-morph-search]");
    var empty = dlg.querySelector("[data-kg-morph-empty]");
    var allWrap = dlg.querySelector("[data-kg-morph-all-wrap]");
    var allList = dlg.querySelector("[data-kg-morph-all-list]");
    var query = input ? input.value.trim().toLowerCase() : "";
    var words = query ? query.split(/\s+/).filter(Boolean) : [];
    var totalShown = 0;
    var seenTerms = Object.create(null);

    dlg.querySelectorAll("[data-kg-morph-group]").forEach(function (group) {
      var groupShown = 0;
      group.querySelectorAll("dl > div").forEach(function (row) {
        var dt = row.querySelector("dt");
        var termKey = dt ? dt.textContent.trim().toLowerCase() : "";
        var hay = row.textContent.toLowerCase();
        var match = !words.length || words.every(function (w) { return hay.indexOf(w) !== -1; });
        row.hidden = !match;
        if (match) {
          groupShown++;
          totalShown++;
          if (words.length && termKey) seenTerms[termKey] = true;
        }
      });
      group.hidden = words.length > 0 && groupShown === 0;
    });

    if (allWrap && allList) {
      var allShown = 0;
      var allLoaded = allList.dataset.kgLoaded === "1";
      if (allLoaded) {
        allList.querySelectorAll(":scope > div").forEach(function (row) {
          var dt = row.querySelector("dt");
          var termKey = dt ? dt.textContent.trim().toLowerCase() : "";
          var hay = row.textContent.toLowerCase();
          var dup = words.length > 0 && termKey && seenTerms[termKey];
          var match = !words.length || (!dup && words.every(function (w) { return hay.indexOf(w) !== -1; }));
          row.hidden = !match;
          if (match) {
            allShown++;
            totalShown++;
          }
        });
      }
      if (words.length > 0) {
        if (allLoaded) {
          allWrap.hidden = allShown === 0;
          if (allShown > 0 && !allWrap.open) {
            allWrap.dataset.autoOpened = "1";
            allWrap.open = true;
          }
        } else {
          allWrap.hidden = false;
        }
      } else {
        allWrap.hidden = false;
        if (allWrap.dataset.autoOpened === "1") {
          allWrap.open = false;
          delete allWrap.dataset.autoOpened;
        }
      }
    }

    if (empty) {
      var stillLoading = Boolean(allWrap && allList && allList.dataset.kgLoaded !== "1" && words.length > 0 && morphGlossaryPromise);
      empty.hidden = !words.length || totalShown > 0 || stillLoading;
    }
  }

  function ensureFullMorphGlossary(dlg) {
    if (!dlg) return;
    var list = dlg.querySelector("[data-kg-morph-all-list]");
    var status = dlg.querySelector("[data-kg-morph-all-status]");
    if (!list || list.dataset.kgLoaded === "1") {
      filterMorphGlossary(dlg);
      return;
    }
    if (morphGlossaryCache) {
      renderFullMorphGlossary(dlg, morphGlossaryCache);
      filterMorphGlossary(dlg);
      return;
    }
    if (status) {
      status.hidden = false;
      status.innerHTML = '<span class="inline-flex items-center gap-2 text-sm text-gray-600"><span class="loading-spinner loading-spinner-xs" aria-hidden="true"></span><span>Loading</span></span>';
    }
    var url = dlg.dataset.glossaryUrl || "/taxonomy/morphology-glossary/";
    if (!morphGlossaryPromise) {
      morphGlossaryPromise = fetch(url)
        .then(function (res) {
          if (res.redirected || !res.ok) throw new Error(res.status);
          return res.json();
        })
        .then(function (data) {
          morphGlossaryCache = data;
          morphGlossaryPromise = null;
          return data;
        })
        .catch(function (err) {
          morphGlossaryPromise = null;
          throw err;
        });
    }
    morphGlossaryPromise.then(function (data) {
      if (!dlg.isConnected) return;
      renderFullMorphGlossary(dlg, data);
      filterMorphGlossary(dlg);
    }).catch(function () {
      if (!dlg.isConnected) return;
      var st = dlg.querySelector("[data-kg-morph-all-status]");
      if (st) {
        st.hidden = false;
        st.textContent = "The full glossary could not be loaded.";
      }
      filterMorphGlossary(dlg);
    });
    filterMorphGlossary(dlg);
  }

  document.addEventListener("input", function (e) {
    var pubsSearch = e.target.closest("[data-kg-pubs-search]");
    if (pubsSearch) {
      var pubsDlg = pubsSearch.closest("#kg-publications-dialog");
      if (!pubsDlg) return;
      var url = pubsState.url || pubsDlg.getAttribute("data-pubs-url") || "";
      var q = pubsSearch.value.trim();
      clearTimeout(pubsSearchTimer);
      var delay = q ? 200 : 0;
      pubsSearchTimer = setTimeout(function () {
        fetchPublicationsPage(pubsDlg, url, 1, q);
      }, delay);
      return;
    }
    var morphSearch = e.target.closest("[data-kg-morph-search]");
    if (!morphSearch) return;
    var dlg = morphSearch.closest("#kg-morph-glossary-dialog");
    if (!dlg) return;
    if (morphSearch.value.trim()) ensureFullMorphGlossary(dlg);
    else filterMorphGlossary(dlg);
  });

  document.addEventListener("search", function (e) {
    var pubsSearch = e.target && e.target.closest ? e.target.closest("[data-kg-pubs-search]") : null;
    if (!pubsSearch) return;
    var pubsDlg = pubsSearch.closest("#kg-publications-dialog");
    if (!pubsDlg) return;
    var q = pubsSearch.value.trim();
    if (q !== pubsState.query) {
      clearTimeout(pubsSearchTimer);
      var url = pubsState.url || pubsDlg.getAttribute("data-pubs-url") || "";
      fetchPublicationsPage(pubsDlg, url, 1, q);
    }
  });

  // <details> toggle does not bubble, so listen in capture phase to lazy-load the full glossary on open
  // and track manual toggles of Supporting source (optional) on the Correct tab
  document.addEventListener("toggle", function (e) {
    var wrap = e.target;
    if (!wrap || !wrap.matches) return;
    if (wrap.matches("details.kg-source-optional")) {
      var editForm = wrap.closest("[data-kg-edit-form]");
      if (editForm && editForm.getAttribute("data-kg-kind") === "correct") {
        wrap.dataset.kgUserOpened = wrap.open ? "1" : "0";
      }
      return;
    }
    if (!wrap.matches("[data-kg-morph-all-wrap]")) return;
    if (wrap.open) {
      ensureFullMorphGlossary(wrap.closest("#kg-morph-glossary-dialog"));
    } else {
      delete wrap.dataset.autoOpened;
    }
  }, true);

  document.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && e.target && e.target.closest) {
      var pubsInput = e.target.closest("[data-kg-pubs-search]");
      if (pubsInput) {
        e.preventDefault();
        var pubsDlg = pubsInput.closest("#kg-publications-dialog");
        if (pubsDlg) {
          clearTimeout(pubsSearchTimer);
          var url = pubsState.url || pubsDlg.getAttribute("data-pubs-url") || "";
          fetchPublicationsPage(pubsDlg, url, 1, pubsInput.value.trim());
        }
        return;
      }
    }
    var tab = e.target && e.target.closest ? e.target.closest("[data-kg-tab]") : null;
    if (!tab) return;
    var tablist = tab.closest('[role="tablist"]');
    var form = tab.closest("[data-kg-edit-form]");
    if (!tablist || !form) return;
    var tabs = Array.prototype.slice.call(tablist.querySelectorAll("[data-kg-tab]"));
    var idx = tabs.indexOf(tab);
    if (idx === -1) return;
    var nextIdx = -1;
    if (e.key === "ArrowRight") nextIdx = (idx + 1) % tabs.length;
    else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + tabs.length) % tabs.length;
    else if (e.key === "Home") nextIdx = 0;
    else if (e.key === "End") nextIdx = tabs.length - 1;
    else if (e.key === "Enter" || e.key === " ") nextIdx = idx;
    if (nextIdx === -1) return;
    e.preventDefault();
    var targetTab = tabs[nextIdx];
    var radio = targetTab.querySelector('input[name="kind"]');
    if (radio) radio.checked = true;
    syncEditTabs(form);
    targetTab.focus();
  });

  document.addEventListener("click", function (e) {
    if (!e.target || typeof e.target.closest !== "function") return;
    // Open / close / paginate lazy-loaded Publications modal
    var pubsOpen = e.target.closest("[data-kg-pubs-open]");
    if (pubsOpen) {
      e.preventDefault();
      var scope = pubsOpen.closest(".kg") || document;
      var pubsDlg = scope.querySelector("#kg-publications-dialog") || document.getElementById("kg-publications-dialog");
      if (!pubsDlg) return;
      var pubsUrl = pubsOpen.getAttribute("data-pubs-url") || pubsDlg.getAttribute("data-pubs-url") || "";
      var pubsInput = pubsDlg.querySelector("[data-kg-pubs-search]");
      if (pubsInput) pubsInput.value = "";
      clearTimeout(pubsSearchTimer);
      pubsState = { dlg: pubsDlg, url: pubsUrl, page: 1, totalPages: 1, query: "" };
      if (!pubsDlg.open && typeof pubsDlg.showModal === "function") pubsDlg.showModal();
      fetchPublicationsPage(pubsDlg, pubsUrl, 1, "");
      return;
    }
    var pubsPrev = e.target.closest("[data-kg-pubs-prev]");
    if (pubsPrev) {
      var prevDlg = pubsPrev.closest("#kg-publications-dialog");
      if (prevDlg && pubsState.page > 1) {
        fetchPublicationsPage(prevDlg, pubsState.url || prevDlg.getAttribute("data-pubs-url") || "", pubsState.page - 1, pubsState.query);
      }
      return;
    }
    var pubsNext = e.target.closest("[data-kg-pubs-next]");
    if (pubsNext) {
      var nextDlg = pubsNext.closest("#kg-publications-dialog");
      if (nextDlg && pubsState.page < pubsState.totalPages) {
        fetchPublicationsPage(nextDlg, pubsState.url || nextDlg.getAttribute("data-pubs-url") || "", pubsState.page + 1, pubsState.query);
      }
      return;
    }
    var pubsRetry = e.target.closest("[data-kg-pubs-retry]");
    if (pubsRetry) {
      var retryDlg = pubsRetry.closest("#kg-publications-dialog");
      if (retryDlg) {
        fetchPublicationsPage(retryDlg, pubsState.url || retryDlg.getAttribute("data-pubs-url") || "", pubsState.page || 1, pubsState.query);
      }
      return;
    }
    var pubsClose = e.target.closest("[data-kg-pubs-close]");
    if (pubsClose) {
      closePublicationsDialog(pubsClose.closest("dialog"));
      return;
    }
    if (e.target && e.target.id === "kg-publications-dialog" && e.target.open) {
      closePublicationsDialog(e.target);
      return;
    }
    // Open / close Morphology terms guide modal without toggling its enclosing <details> summary
    var morphOpen = e.target.closest("[data-kg-morph-info]");
    if (morphOpen) {
      e.preventDefault();
      e.stopPropagation();
      var morphDlg = document.getElementById("kg-morph-glossary-dialog");
      if (morphDlg && typeof morphDlg.showModal === "function" && !morphDlg.open) {
        morphDlg.showModal();
        var body = morphDlg.querySelector(".kg-info-body");
        if (body) body.scrollTop = 0;
      }
      return;
    }
    var morphClose = e.target.closest("[data-kg-morph-close]");
    if (morphClose) {
      var morphDlgClose = morphClose.closest("dialog");
      if (morphDlgClose && morphDlgClose.open) morphDlgClose.close();
      return;
    }
    if (e.target && e.target.id === "kg-morph-glossary-dialog" && e.target.open) {
      e.target.close();
      return;
    }
    // Open / close Taxonomy Browser "How it works" modal
    var infoOpen = e.target.closest("[data-kg-info-open]");
    if (infoOpen) {
      var infoDlg = document.getElementById("taxonomy-info-dialog");
      if (infoDlg && !infoDlg.open) infoDlg.showModal();
      return;
    }
    var infoClose = e.target.closest("[data-kg-info-close]");
    if (infoClose) {
      var infoDlgClose = infoClose.closest("dialog");
      if (infoDlgClose && infoDlgClose.open) infoDlgClose.close();
      return;
    }
    if (e.target && e.target.id === "taxonomy-info-dialog" && e.target.open) {
      e.target.close();
      return;
    }
    // Open collapsible section when a jump link targets #kg-...
    var jumpLink = e.target.closest('a[href^="#kg-"]');
    if (jumpLink) {
      var target = document.getElementById(jumpLink.getAttribute("href").slice(1));
      if (target && target.tagName === "DETAILS") {
        target.open = true;
      }
      return;
    }
    var validateBtn = e.target.closest("[data-fact-validate]");
    if (validateBtn) {
      e.preventDefault();
      e.stopPropagation();
      if (validateBtn.disabled) return;
      var factId = validateBtn.dataset.factValidate;
      var currentlyValidated = validateBtn.dataset.validated === "1";
      var action = currentlyValidated ? "unvalidate" : "validate";
      var url = validateBtn.dataset.validateUrl || ("/taxonomy/fact/" + encodeFactIdPath(factId) + "/validate/");
      var csrf = getCsrfToken();
      var body = new FormData();
      body.append("action", action);
      if (csrf) body.append("csrfmiddlewaretoken", csrf);
      var headers = { "X-Requested-With": "XMLHttpRequest", "Accept": "application/json" };
      if (csrf) headers["X-CSRFToken"] = csrf;
      validateBtn.disabled = true;
      validateBtn.classList.add("is-busy");
      var errHost = validateBtn.closest(".kg-collapsible-body") || validateBtn.closest(".kg");
      var staleErr = errHost ? errHost.querySelector(".kg-validate-error") : null;
      if (staleErr) staleErr.remove();
      beginTabLoad();
      fetch(inMode(url), {
        method: "POST",
        credentials: "same-origin",
        headers: headers,
        body: body
      }).then(function (res) {
        if (res.redirected) throw new Error("redirect");
        return res.json().catch(function () { return {}; }).then(function (data) {
          if (!res.ok || !data || data.ok === false) {
            throw new Error((data && data.error) || "Could not update validation.");
          }
          return data;
        });
      }).then(function (data) {
        if (window.taxonomyClientCache) window.taxonomyClientCache.clear();
        syncFactValidatedUI(factId, Boolean(data.validated), data.title || "");
      }).catch(function (err) {
        var msg = (err && err.message && err.message !== "redirect")
          ? err.message
          : "Could not update validation. Please try again.";
        if (errHost) {
          var note = document.createElement("p");
          note.className = "kg-error kg-validate-error";
          note.setAttribute("role", "alert");
          note.textContent = msg;
          errHost.prepend(note);
        }
      }).finally(function () {
        validateBtn.disabled = false;
        validateBtn.classList.remove("is-busy");
        endTabLoad();
      });
      return;
    }
    var editBtn = e.target.closest("[data-fact-edit]");
    if (editBtn) { openFact(editBtn.dataset.factEdit); return; }
    var flagBtn = e.target.closest("[data-fact-flag]");
    if (flagBtn) { openFact(flagBtn.dataset.factFlag, false, true); return; }
    var fact = e.target.closest("[data-fact]");
    if (fact) { openFact(fact.getAttribute("data-fact") || fact.dataset.fact); return; }
    var question = e.target.closest("[data-kg-question]");
    if (question) {
      var why = document.getElementById("kg-why");
      why.hidden = !why.hidden;
      question.setAttribute("aria-expanded", String(!why.hidden));
      return;
    }
    var cancelFlag = e.target.closest("[data-kg-question-cancel]");
    if (cancelFlag) {
      var whyForm = document.getElementById("kg-why");
      var toggleBtn = document.querySelector("[data-kg-question]");
      if (whyForm) whyForm.hidden = true;
      if (toggleBtn) toggleBtn.setAttribute("aria-expanded", "false");
      return;
    }
    var form = e.target.closest("[data-kg-load]");
    if (form) {
      e.preventDefault();
      e.stopPropagation();   // do not toggle an enclosing <details> summary when clicking "+ Add"
      load(form.getAttribute("data-kg-load") || form.dataset.kgLoad, "");
      return;
    }
    var every = e.target.closest("[data-kg-every]");
    if (every) { openFact(every.dataset.kgEvery, true); return; }
    var all = e.target.closest("[data-kg-all]");
    if (all) {
      all.previousElementSibling.querySelectorAll(":scope > [hidden], :scope > tbody > [hidden]").forEach(function (one) { one.hidden = false; });
      all.remove();
    }
  });

  // Prevent Space keyup on an info button inside <summary> from toggling its enclosing <details>
  document.addEventListener("keyup", function (e) {
    if (e.key === " " && e.target && e.target.closest && e.target.closest("[data-kg-morph-info]")) {
      e.preventDefault();
      e.stopPropagation();
    }
  });

  // Interactive consensus anatomy pins on the lead specimen photo (includes/taxon_glance.html)
  function initLeadMorphPins(scope) {
    (scope || document).querySelectorAll("[data-kg-lead-pins]").forEach(function (wrap) {
      if (wrap.dataset.kgPinsReady === "1") return;
      wrap.dataset.kgPinsReady = "1";
      var stage = wrap.querySelector("[data-kg-lead-stage]");
      var img = stage ? stage.querySelector("img") : null;
      var layer = wrap.querySelector("[data-kg-pin-layer]");
      var tooltip = wrap.querySelector("[data-kg-pin-tooltip]");
      var toggle = wrap.querySelector("[data-kg-pins-toggle]");
      var dataEl = wrap.querySelector("script[type='application/json']");
      if (!stage || !img || !layer || !toggle) return;

      var pins = [];
      try { pins = dataEl ? JSON.parse(dataEl.textContent) : []; } catch (err) { pins = []; }
      var bx = parseFloat(wrap.getAttribute("data-bbox-x"));
      var by = parseFloat(wrap.getAttribute("data-bbox-y"));
      var bw = parseFloat(wrap.getAttribute("data-bbox-w"));
      var bh = parseFloat(wrap.getAttribute("data-bbox-h"));
      if (!isFinite(bx) || !isFinite(by) || !isFinite(bw) || !isFinite(bh)) return;

      function positionLayerAndDots() {
        var boxW = img.clientWidth;
        var boxH = img.clientHeight;
        var natW = img.naturalWidth;
        var natH = img.naturalHeight;
        if (boxW && boxH && natW && natH) {
          var scale = Math.min(boxW / natW, boxH / natH);
          var drawW = natW * scale;
          var drawH = natH * scale;
          var offX = img.offsetLeft + (boxW - drawW) / 2;
          var offY = img.offsetTop + (boxH - drawH) / 2;
          layer.style.left = offX.toFixed(1) + "px";
          layer.style.top = offY.toFixed(1) + "px";
          layer.style.width = drawW.toFixed(1) + "px";
          layer.style.height = drawH.toFixed(1) + "px";
          layer.style.right = "auto";
          layer.style.bottom = "auto";
        }
        layer.querySelectorAll("[data-kg-pin-dot]").forEach(function (dot) {
          var px = parseFloat(dot.getAttribute("data-pin-x"));
          var py = parseFloat(dot.getAttribute("data-pin-y"));
          if (!isFinite(px) || !isFinite(py)) return;
          var leftPct = Math.max(0, Math.min(100, (bx + px * bw) * 100));
          var topPct = Math.max(0, Math.min(100, (by + py * bh) * 100));
          dot.style.left = leftPct.toFixed(3) + "%";
          dot.style.top = topPct.toFixed(3) + "%";
        });
      }

      function hideTooltip() {
        if (tooltip) tooltip.hidden = true;
        layer.querySelectorAll("[data-kg-pin-dot].is-active").forEach(function (d) { d.classList.remove("is-active"); });
      }

      function showTooltip(dot) {
        if (!tooltip) return;
        var idx = parseInt(dot.getAttribute("data-pin-idx"), 10);
        var pin = pins[idx];
        if (!pin) return;
        layer.querySelectorAll("[data-kg-pin-dot].is-active").forEach(function (d) { d.classList.remove("is-active"); });
        dot.classList.add("is-active");
        tooltip.textContent = "";

        var head = document.createElement("div");
        head.className = "kg-pin-tooltip-head";
        var title = document.createElement("span");
        title.className = "kg-pin-tooltip-title";
        var rawLabel = pin.label || pin.body_part || "Body part";
        title.textContent = rawLabel.charAt(0).toUpperCase() + rawLabel.slice(1);
        head.appendChild(title);

        var closeBtn = document.createElement("button");
        closeBtn.type = "button";
        closeBtn.className = "kg-pin-tooltip-close hit-area";
        closeBtn.setAttribute("aria-label", "Close");
        var icon = document.createElement("i");
        icon.className = "fi fi-rr-cross-small";
        icon.setAttribute("aria-hidden", "true");
        closeBtn.appendChild(icon);
        closeBtn.addEventListener("click", function (ev) {
          ev.preventDefault();
          ev.stopPropagation();
          hideTooltip();
        });
        head.appendChild(closeBtn);
        tooltip.appendChild(head);

        var list = document.createElement("ul");
        list.className = "kg-pin-tooltip-list";
        var traits = Array.isArray(pin.traits) ? pin.traits : [];
        if (traits.length) {
          traits.slice(0, 6).forEach(function (t) {
            var li = document.createElement("li");
            if (typeof t === "string") {
              li.textContent = t;
            } else {
              var parts = [];
              if (t.aspect) parts.push(t.aspect + ": " + (t.label || ""));
              else if (t.label) parts.push(t.label);
              var text = parts.join("");
              if (t.sex) text += " (" + t.sex + ")";
              li.textContent = text;
            }
            list.appendChild(li);
          });
        } else {
          var emptyLi = document.createElement("li");
          emptyLi.textContent = pin.curator_verified ? "Curator-verified anatomy landmark" : "Consensus anatomy landmark";
          list.appendChild(emptyLi);
        }
        tooltip.appendChild(list);
        tooltip.hidden = false;
      }

      toggle.addEventListener("click", function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        var nextOn = layer.hidden;
        layer.hidden = !nextOn;
        toggle.setAttribute("aria-pressed", String(nextOn));
        if (nextOn) {
          positionLayerAndDots();
        } else {
          hideTooltip();
        }
      });

      var supportsHover = Boolean(
        window.matchMedia && window.matchMedia("(hover: hover) and (pointer: fine)").matches
      );
      layer.querySelectorAll("[data-kg-pin-dot]").forEach(function (dot) {
        var lastPointerDownAt = 0;
        var openedByPointerFocus = false;
        dot.addEventListener("pointerdown", function () {
          lastPointerDownAt = Date.now();
          openedByPointerFocus = false;
        });
        dot.addEventListener("click", function (ev) {
          ev.preventDefault();
          ev.stopPropagation();
          if (openedByPointerFocus) {
            openedByPointerFocus = false;
            return;
          }
          if (dot.classList.contains("is-active") && tooltip && !tooltip.hidden) {
            hideTooltip();
          } else {
            showTooltip(dot);
          }
        });
        if (supportsHover) {
          dot.addEventListener("mouseenter", function () { showTooltip(dot); });
        }
        dot.addEventListener("focus", function () {
          var alreadyOpen = dot.classList.contains("is-active") && tooltip && !tooltip.hidden;
          if (!alreadyOpen) {
            showTooltip(dot);
            if (Date.now() - lastPointerDownAt < 500) {
              openedByPointerFocus = true;
            }
          }
        });
      });

      function cleanupLeadListeners() {
        document.removeEventListener("click", onDocClick);
        document.removeEventListener("keydown", onDocKeydown);
        window.removeEventListener("resize", onWinResize);
      }
      function onDocClick(ev) {
        if (!wrap.isConnected) { cleanupLeadListeners(); return; }
        if (!wrap.contains(ev.target)) hideTooltip();
      }
      function onDocKeydown(ev) {
        if (!wrap.isConnected) { cleanupLeadListeners(); return; }
        if (ev.key === "Escape") hideTooltip();
      }
      function onWinResize() {
        if (!wrap.isConnected) { cleanupLeadListeners(); return; }
        positionLayerAndDots();
      }
      document.addEventListener("click", onDocClick);
      document.addEventListener("keydown", onDocKeydown);

      img.addEventListener("load", positionLayerAndDots);
      window.addEventListener("resize", onWinResize);
      positionLayerAndDots();
    });
  }
  initLeadMorphPins(document);
  initEditTabs(document);

  // Interactive SVG viewBox zoom and drag (pan) on world distribution maps (includes/taxon_map.html)
  var MAP_BASE_W = 1000;
  var MAP_BASE_H = 453;
  var MAP_MIN_ZOOM = 1;
  var MAP_MAX_ZOOM = 8;
  var MAP_BUTTON_STEP = 1.6;
  var MAP_DRAG_THRESHOLD = 4;

  function formatMapNum(n) {
    return String(Math.round(n * 1000) / 1000);
  }

  function clampMapView(zoom, x, y) {
    var z = Number(zoom);
    if (!isFinite(z) || z <= MAP_MIN_ZOOM + 1e-4) {
      return { zoom: MAP_MIN_ZOOM, x: 0, y: 0, w: MAP_BASE_W, h: MAP_BASE_H };
    }
    if (z > MAP_MAX_ZOOM) z = MAP_MAX_ZOOM;
    var w = MAP_BASE_W / z;
    var h = MAP_BASE_H / z;
    var maxX = Math.max(0, MAP_BASE_W - w);
    var maxY = Math.max(0, MAP_BASE_H - h);
    var cx = Number(x);
    var cy = Number(y);
    if (!isFinite(cx)) cx = 0;
    if (!isFinite(cy)) cy = 0;
    if (cx < 0) cx = 0;
    else if (cx > maxX) cx = maxX;
    if (cy < 0) cy = 0;
    else if (cy > maxY) cy = maxY;
    return { zoom: z, x: cx, y: cy, w: w, h: h };
  }

  function zoomMapAt(view, targetZoom, fx, fy) {
    var clampedFx = Math.max(0, Math.min(1, isFinite(fx) ? fx : 0.5));
    var clampedFy = Math.max(0, Math.min(1, isFinite(fy) ? fy : 0.5));
    var nextZ = Number(targetZoom);
    if (!isFinite(nextZ) || nextZ <= MAP_MIN_ZOOM + 1e-4) {
      return clampMapView(MAP_MIN_ZOOM, 0, 0);
    }
    if (nextZ > MAP_MAX_ZOOM) nextZ = MAP_MAX_ZOOM;
    var svgX = view.x + clampedFx * view.w;
    var svgY = view.y + clampedFy * view.h;
    var nextW = MAP_BASE_W / nextZ;
    var nextH = MAP_BASE_H / nextZ;
    return clampMapView(nextZ, svgX - clampedFx * nextW, svgY - clampedFy * nextH);
  }

  function panMapByPixels(view, dx, dy, rectW, rectH) {
    if (!rectW || !rectH || view.zoom <= MAP_MIN_ZOOM + 1e-4) return view;
    var nextX = view.x - (dx / rectW) * view.w;
    var nextY = view.y - (dy / rectH) * view.h;
    return clampMapView(view.zoom, nextX, nextY);
  }

  function pinchMapStep(view, prevDist, nextDist, prevFx, prevFy, nextFx, nextFy) {
    if (!(prevDist >= 1) || !(nextDist >= 1)) return view;
    var pFx = Math.max(0, Math.min(1, isFinite(prevFx) ? prevFx : 0.5));
    var pFy = Math.max(0, Math.min(1, isFinite(prevFy) ? prevFy : 0.5));
    var nFx = Math.max(0, Math.min(1, isFinite(nextFx) ? nextFx : pFx));
    var nFy = Math.max(0, Math.min(1, isFinite(nextFy) ? nextFy : pFy));
    var nextZ = view.zoom * (nextDist / prevDist);
    if (!isFinite(nextZ) || nextZ <= MAP_MIN_ZOOM + 1e-4) {
      return clampMapView(MAP_MIN_ZOOM, 0, 0);
    }
    if (nextZ > MAP_MAX_ZOOM) nextZ = MAP_MAX_ZOOM;
    var svgMidX = view.x + pFx * view.w;
    var svgMidY = view.y + pFy * view.h;
    var nextW = MAP_BASE_W / nextZ;
    var nextH = MAP_BASE_H / nextZ;
    return clampMapView(nextZ, svgMidX - nFx * nextW, svgMidY - nFy * nextH);
  }

  function initTaxonMap(mapEl) {
    if (!mapEl) return;
    var viewport = mapEl.querySelector("[data-map-viewport]") || mapEl.querySelector(".kg-map-viewport");
    var svg = viewport ? viewport.querySelector("svg") : null;
    if (!viewport || !svg) return;
    if (viewport.dataset.mapPanZoomBound === "1") return;
    viewport.dataset.mapPanZoomBound = "1";

    var btnIn = viewport.querySelector('[data-map-zoom="in"]');
    var btnOut = viewport.querySelector('[data-map-zoom="out"]');
    var btnReset = viewport.querySelector('[data-map-zoom="reset"]');

    var state = clampMapView(MAP_MIN_ZOOM, 0, 0);
    var activePointers = new Map();
    var drag = null;
    var pinch = null;
    var suppressNextClick = false;
    var suppressTimer = null;
    var windowBound = false;

    function isZoomed() {
      return state.zoom > MAP_MIN_ZOOM + 1e-4;
    }

    function armSuppressClick() {
      suppressNextClick = true;
      clearTimeout(suppressTimer);
      suppressTimer = setTimeout(function () { suppressNextClick = false; }, 120);
    }

    function clearSuppressClick() {
      suppressNextClick = false;
      clearTimeout(suppressTimer);
      suppressTimer = null;
    }

    function isInControls(target) {
      return Boolean(target && target.closest && target.closest(".kg-map-controls, .kg-map-toolbar"));
    }

    function isCountryTarget(target) {
      return Boolean(target && target.closest && target.closest("[data-fact], [data-kg-load]"));
    }

    function restoreFocusIfControlDisabled() {
      var active = document.activeElement;
      if (active && active.disabled && isInControls(active) && viewport.contains(active)) {
        viewport.focus();
      }
    }

    function render() {
      svg.setAttribute(
        "viewBox",
        formatMapNum(state.x) + " " + formatMapNum(state.y) + " " + formatMapNum(state.w) + " " + formatMapNum(state.h)
      );
      viewport.style.setProperty("--kg-map-scale", formatMapNum(state.zoom));
      var zoomed = isZoomed();
      if (zoomed) viewport.setAttribute("data-zoomed", "1");
      else viewport.removeAttribute("data-zoomed");
      if (btnIn) btnIn.disabled = state.zoom >= MAP_MAX_ZOOM - 1e-4;
      if (btnOut) btnOut.disabled = !zoomed;
      if (btnReset) btnReset.disabled = !zoomed;
      restoreFocusIfControlDisabled();
    }

    function applyState(next) {
      state = next;
      render();
    }

    function clientToFrac(clientX, clientY) {
      var rect = svg.getBoundingClientRect();
      if (!rect || rect.width <= 0 || rect.height <= 0) return null;
      return {
        fx: (clientX - rect.left) / rect.width,
        fy: (clientY - rect.top) / rect.height,
        width: rect.width,
        height: rect.height
      };
    }

    function readTwoPointers() {
      var iter = activePointers.values();
      var p1 = iter.next().value;
      var p2 = iter.next().value;
      if (!p1 || !p2) return null;
      return {
        dist: Math.hypot(p2.x - p1.x, p2.y - p1.y),
        midX: (p1.x + p2.x) / 2,
        midY: (p1.y + p2.y) / 2
      };
    }

    function releaseCaptureSafe(pointerId) {
      try {
        if (viewport.hasPointerCapture && viewport.hasPointerCapture(pointerId)) {
          viewport.releasePointerCapture(pointerId);
        }
      } catch (err) {}
    }

    function bindWindowPointerEnd() {
      if (windowBound) return;
      windowBound = true;
      window.addEventListener("pointerup", endPointer);
      window.addEventListener("pointercancel", endPointer);
    }

    function unbindWindowPointerEnd() {
      if (!windowBound) return;
      windowBound = false;
      window.removeEventListener("pointerup", endPointer);
      window.removeEventListener("pointercancel", endPointer);
    }

    if (btnIn) {
      btnIn.addEventListener("click", function (e) {
        e.stopPropagation();
        applyState(zoomMapAt(state, state.zoom * MAP_BUTTON_STEP, 0.5, 0.5));
      });
    }
    if (btnOut) {
      btnOut.addEventListener("click", function (e) {
        e.stopPropagation();
        applyState(zoomMapAt(state, state.zoom / MAP_BUTTON_STEP, 0.5, 0.5));
      });
    }
    if (btnReset) {
      btnReset.addEventListener("click", function (e) {
        e.stopPropagation();
        applyState(clampMapView(MAP_MIN_ZOOM, 0, 0));
      });
    }

    viewport.addEventListener("dragstart", function (e) {
      e.preventDefault();
    });

    // Suppress the click immediately following a drag or pinch so releasing over a country does not open its Fact Card
    viewport.addEventListener("click", function (e) {
      if (!suppressNextClick) return;
      clearSuppressClick();
      if (isInControls(e.target)) return;
      e.preventDefault();
      e.stopPropagation();
    }, true);

    viewport.addEventListener("wheel", function (e) {
      var dy = Number(e.deltaY || 0);
      if (!dy) return;
      if (e.deltaMode === 1) dy *= 16;
      else if (e.deltaMode === 2) dy *= 100;
      // At 1x zoom, scrolling out/down must not trap normal page scrolling
      if (!isZoomed() && dy > 0) return;
      e.preventDefault();
      var pt = clientToFrac(e.clientX, e.clientY);
      if (!pt) return;
      var clampedDy = Math.max(-240, Math.min(240, dy));
      var intensity = e.ctrlKey ? 0.01 : 0.0025;
      var factor = Math.exp(-clampedDy * intensity);
      applyState(zoomMapAt(state, state.zoom * factor, pt.fx, pt.fy));
    }, { passive: false });

    viewport.addEventListener("dblclick", function (e) {
      if (isInControls(e.target) || isCountryTarget(e.target)) return;
      e.preventDefault();
      if (state.zoom >= MAP_MAX_ZOOM - 1e-2) {
        applyState(clampMapView(MAP_MIN_ZOOM, 0, 0));
        return;
      }
      var pt = clientToFrac(e.clientX, e.clientY);
      if (!pt) return;
      applyState(zoomMapAt(state, Math.min(MAP_MAX_ZOOM, state.zoom * 2), pt.fx, pt.fy));
    });

    viewport.addEventListener("pointerdown", function (e) {
      if (isInControls(e.target)) return;
      if (e.pointerType === "mouse" && e.button !== 0) return;
      clearSuppressClick();
      if (e.pointerType === "mouse") activePointers.clear();
      activePointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      bindWindowPointerEnd();

      if (activePointers.size === 2) {
        var pair = readTwoPointers();
        if (pair) {
          pinch = { dist: pair.dist, midX: pair.midX, midY: pair.midY };
          drag = { pointerId: null, startX: pair.midX, startY: pair.midY, prevX: pair.midX, prevY: pair.midY, moved: true };
          viewport.setAttribute("data-dragging", "1");
          activePointers.forEach(function (_, pid) {
            try { viewport.setPointerCapture(pid); } catch (err) {}
          });
        }
        return;
      }

      if (activePointers.size === 1) {
        pinch = null;
        drag = {
          pointerId: e.pointerId,
          startX: e.clientX,
          startY: e.clientY,
          prevX: e.clientX,
          prevY: e.clientY,
          moved: false
        };
      }
    });

    viewport.addEventListener("pointermove", function (e) {
      if (!activePointers.has(e.pointerId)) return;
      activePointers.set(e.pointerId, { x: e.clientX, y: e.clientY });

      if (activePointers.size >= 2) {
        var pair = readTwoPointers();
        if (!pair) return;
        if (!pinch) {
          pinch = { dist: pair.dist, midX: pair.midX, midY: pair.midY };
          return;
        }
        var rect = svg.getBoundingClientRect();
        if (rect && rect.width > 0 && rect.height > 0) {
          var prevFx = (pinch.midX - rect.left) / rect.width;
          var prevFy = (pinch.midY - rect.top) / rect.height;
          var nextFx = (pair.midX - rect.left) / rect.width;
          var nextFy = (pair.midY - rect.top) / rect.height;
          applyState(pinchMapStep(state, pinch.dist, pair.dist, prevFx, prevFy, nextFx, nextFy));
        }
        pinch = { dist: pair.dist, midX: pair.midX, midY: pair.midY };
        if (drag) drag.moved = true;
        return;
      }

      if (!drag || drag.pointerId !== e.pointerId) return;
      if (!isZoomed()) return;

      if (!drag.moved) {
        var threshold = e.pointerType === "touch" ? 8 : MAP_DRAG_THRESHOLD;
        if (Math.hypot(e.clientX - drag.startX, e.clientY - drag.startY) <= threshold) return;
        drag.moved = true;
        viewport.setAttribute("data-dragging", "1");
        try { viewport.setPointerCapture(e.pointerId); } catch (err) {}
      }

      var box = svg.getBoundingClientRect();
      if (box && box.width > 0 && box.height > 0) {
        var dx = e.clientX - drag.prevX;
        var dy = e.clientY - drag.prevY;
        applyState(panMapByPixels(state, dx, dy, box.width, box.height));
      }
      drag.prevX = e.clientX;
      drag.prevY = e.clientY;
    });

    function endPointer(e) {
      if (!viewport.isConnected) {
        activePointers.clear();
        unbindWindowPointerEnd();
        return;
      }
      if (!activePointers.has(e.pointerId)) return;
      activePointers.delete(e.pointerId);
      releaseCaptureSafe(e.pointerId);

      if (activePointers.size >= 2) {
        var pair = readTwoPointers();
        pinch = pair ? { dist: pair.dist, midX: pair.midX, midY: pair.midY } : null;
        return;
      }

      if (activePointers.size === 1) {
        // Transition smoothly from two-finger pinch to single-finger drag without a position jump
        pinch = null;
        var remainingId = activePointers.keys().next().value;
        var remainingPt = activePointers.get(remainingId);
        drag = {
          pointerId: remainingId,
          startX: remainingPt.x,
          startY: remainingPt.y,
          prevX: remainingPt.x,
          prevY: remainingPt.y,
          moved: true
        };
        if (!isZoomed()) viewport.removeAttribute("data-dragging");
        return;
      }

      unbindWindowPointerEnd();
      var wasDrag = Boolean(drag && drag.moved);
      pinch = null;
      drag = null;
      viewport.removeAttribute("data-dragging");
      if (wasDrag) armSuppressClick();
    }

    viewport.addEventListener("pointerup", endPointer);
    viewport.addEventListener("pointercancel", endPointer);

    viewport.addEventListener("keydown", function (e) {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "+" || e.key === "=") {
        e.preventDefault();
        applyState(zoomMapAt(state, state.zoom * MAP_BUTTON_STEP, 0.5, 0.5));
        return;
      }
      if (e.key === "-" || e.key === "_") {
        e.preventDefault();
        applyState(zoomMapAt(state, state.zoom / MAP_BUTTON_STEP, 0.5, 0.5));
        return;
      }
      if (e.key === "0") {
        e.preventDefault();
        applyState(clampMapView(MAP_MIN_ZOOM, 0, 0));
        return;
      }
      if (!isZoomed()) return;
      var stepX = state.w * 0.15;
      var stepY = state.h * 0.15;
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        applyState(clampMapView(state.zoom, state.x - stepX, state.y));
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        applyState(clampMapView(state.zoom, state.x + stepX, state.y));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        applyState(clampMapView(state.zoom, state.x, state.y - stepY));
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        applyState(clampMapView(state.zoom, state.x, state.y + stepY));
      }
    });

    render();
  }

  function initTaxonMaps(root) {
    var scope = root || document;
    if (!scope) return;
    if (scope.matches && scope.matches(".kg-map")) {
      initTaxonMap(scope);
      return;
    }
    if (scope.querySelectorAll) {
      scope.querySelectorAll(".kg-map").forEach(initTaxonMap);
    }
  }

  initTaxonMaps.math = {
    BASE_W: MAP_BASE_W,
    BASE_H: MAP_BASE_H,
    MIN_ZOOM: MAP_MIN_ZOOM,
    MAX_ZOOM: MAP_MAX_ZOOM,
    BUTTON_STEP: MAP_BUTTON_STEP,
    DRAG_THRESHOLD: MAP_DRAG_THRESHOLD,
    formatNum: formatMapNum,
    clampView: clampMapView,
    zoomAt: zoomMapAt,
    panByPixels: panMapByPixels,
    pinchStep: pinchMapStep
  };
  window.initTaxonMaps = initTaxonMaps;

  initTaxonMaps(document);
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      initTaxonMaps(document);
    });
  }

  // Intercept AJAX forms inside #fact-dialog AND full-page fact-update forms with confirmation modal
  document.addEventListener("submit", function (e) {
    var ajaxForm = e.target.closest("[data-kg-form]");
    if (ajaxForm) {
      e.preventDefault();
      var submitter = e.submitter;
      var kindInput = ajaxForm.querySelector('input[name="kind"]:checked');
      var isDelete = Boolean(kindInput && kindInput.value === "remove");
      var confirmMsg = isDelete
        ? (ajaxForm.getAttribute("data-kg-confirm-delete") || "Are you sure you want to delete this fact from the taxon page?")
        : ajaxForm.getAttribute("data-kg-confirm");
      if (confirmMsg) {
        var confirmOpts = isDelete
          ? { title: "Confirm fact deletion", okLabel: "Delete fact", danger: true }
          : { title: "Confirm fact update", okLabel: "Confirm update", danger: false };
        askConfirm(confirmMsg, function () { submitAjaxForm(ajaxForm, submitter); }, confirmOpts);
      } else {
        submitAjaxForm(ajaxForm, submitter);
      }
      return;
    }

    var pageForm = e.target.closest("form[data-kg-confirm]");
    if (!pageForm) return;
    if (pageForm.dataset.kgConfirmed === "1") {
      delete pageForm.dataset.kgConfirmed;
      return;
    }
    e.preventDefault();
    var btn = e.submitter;
    var msg = pageForm.getAttribute("data-kg-confirm") || "Are you sure you want to save this change?";
    askConfirm(msg, function () {
      if (btn && btn.name) {
        var hidden = pageForm.querySelector("input[data-kg-submitter]");
        if (!hidden) {
          hidden = document.createElement("input");
          hidden.type = "hidden";
          hidden.setAttribute("data-kg-submitter", "1");
          pageForm.appendChild(hidden);
        }
        hidden.name = btn.name;
        hidden.value = btn.value;
      }
      pageForm.dataset.kgConfirmed = "1";
      if (window.showPageLoading) window.showPageLoading(false);
      HTMLFormElement.prototype.submit.call(pageForm);
    });
  });

  // Sync edit-fact tabs when a radio tab changes, and handle the list of changes tick-all checkbox
  document.addEventListener("change", function (e) {
    if (e.target && e.target.matches && e.target.matches('[data-kg-edit-form] input[name="kind"]')) {
      syncEditTabs(e.target.closest("[data-kg-edit-form]"));
      return;
    }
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
    if (window.progressiveImages) window.progressiveImages(section);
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

  // A link can open a page at one fact: ...#fact=<its id> (the Flagged for review queue does)
  var asked = /^#fact=(.+)/.exec(location.hash);
  if (asked) openFact(decodeURIComponent(asked[1]));
  // On a phone the row of lists on the Edit facts page scrolls sideways: bring the chosen one into view
  var chosen = document.querySelector('.kg-lists [aria-selected="true"]');
  if (chosen) chosen.scrollIntoView({ block: "nearest", inline: "nearest" });

  window.highlightFlaggedSections = function (root) {
    if (!root || !document.querySelector("[data-kg-flagged-filter]")) return;
    root.querySelectorAll("details.kg-collapsible.kg-section").forEach(function (det) {
      if (det.querySelector(".kg-flagged-badge")) {
        det.open = true;
        det.querySelectorAll("li[hidden], .kg-pill-wrap[hidden]").forEach(function (el) {
          if (el.querySelector(".kg-flagged-badge")) el.hidden = false;
        });
      }
    });
  };

  window.highlightContentiousSections = function (root) {
    if (!root || !document.querySelector("[data-kg-contentious-filter]")) return;
    root.querySelectorAll("details.kg-collapsible.kg-section").forEach(function (det) {
      if (det.id === "kg-differ") {
        det.open = true;
        det.querySelectorAll("li[hidden]").forEach(function (el) { el.hidden = false; });
        return;
      }
      if (det.querySelector('[data-contentious="1"]')) {
        det.open = true;
        det.querySelectorAll("li[hidden], .kg-pill-wrap[hidden]").forEach(function (el) {
          if (el.querySelector('[data-contentious="1"]')) el.hidden = false;
        });
      }
    });
  };

  // For the taxonomy browser: put the facts of a species, or the whole panel of a group, into an element.
  var panelLoadSeq = 0;
  window.loadTaxonFacts = function (element, url) {
    element.dataset.kgUrl = url;
    var mySeq = ++panelLoadSeq;
    element.dataset.kgSeq = String(mySeq);

    function rescuePanelCollapsibles() {
      var taxDet = document.getElementById("taxonomy-details-section");
      var syn = document.getElementById("synonyms-section");
      if (taxDet && element.contains(taxDet) && element.parentNode) {
        element.insertAdjacentElement("afterend", taxDet);
      }
      if (syn && element.contains(syn) && element.parentNode) {
        if (taxDet && taxDet.parentNode === element.parentNode) {
          taxDet.insertAdjacentElement("afterend", syn);
        } else {
          element.insertAdjacentElement("afterend", syn);
        }
      }
      return { taxDet: taxDet, syn: syn };
    }
    function applyPanelHtml(html) {
      if (!element.isConnected || Number(element.dataset.kgSeq) !== mySeq) return;
      var rescued = rescuePanelCollapsibles();
      element.innerHTML = html;
      var glance = element.querySelector('[data-testid="glance-collapsible"]');
      if (glance) {
        if (rescued.taxDet) {
          glance.insertAdjacentElement("afterend", rescued.taxDet);
          if (rescued.syn) rescued.taxDet.insertAdjacentElement("afterend", rescued.syn);
        } else if (rescued.syn) {
          glance.insertAdjacentElement("afterend", rescued.syn);
        }
      } else if (rescued.taxDet || rescued.syn) {
        var kgRoot = element.querySelector(".kg");
        if (kgRoot) {
          if (rescued.syn) kgRoot.prepend(rescued.syn);
          if (rescued.taxDet) kgRoot.prepend(rescued.taxDet);
        }
      }
      window.highlightFlaggedSections(element);
      window.highlightContentiousSections(element);
      initLeadMorphPins(element);
      initTaxonMaps(element);
      if (window.progressiveImages) window.progressiveImages(element);   // its large photos, sharp
      var secHash = /^#(kg-[a-z0-9_-]+)$/i.exec(location.hash || "");
      if (secHash) {
        var targetSec = element.querySelector("#" + secHash[1]);
        if (targetSec) {
          if (targetSec.tagName === "DETAILS") targetSec.open = true;
          if (typeof targetSec.scrollIntoView === "function") {
            targetSec.scrollIntoView({ block: "start" });
          }
        }
      }
    }

    var clientCache = (!isEditMode() && window.taxonomyClientCache) ? window.taxonomyClientCache : null;
    if (clientCache) {
      var hit = clientCache.getPanel(inMode(url + "?panel=1"));
      if (typeof hit === "string") {
        applyPanelHtml(hit);
        return Promise.resolve();
      }
    }

    beginTabLoad();
    var req = clientCache
      ? clientCache.fetchPanel(inMode(url + "?panel=1"))
      : fetch(inMode(url + "?panel=1"), {
        credentials: "same-origin",
        headers: { "X-Requested-With": "XMLHttpRequest" }
      }).then(read);

    return req
      .then(applyPanelHtml)
      .catch(function () {
        if (!element.isConnected || Number(element.dataset.kgSeq) !== mySeq) return;
        rescuePanelCollapsibles();
        element.innerHTML = '<p class="kg-note">The facts could not be loaded.</p>';
      })
      .finally(endTabLoad);
  };
})();
