(function () {
  "use strict";

  var rootEl = document.getElementById("taxonomy-key-page");
  if (!rootEl) return;

  var STEP_URL = rootEl.getAttribute("data-step-url") || "";
  var TREE_URL = rootEl.getAttribute("data-tree-url") || "";
  var GLOSSARY_URL = rootEl.getAttribute("data-glossary-url") || "";
  var INITIAL_VIEW = rootEl.getAttribute("data-initial-view") || "step";
  var RAW_CANDIDATES = (rootEl.getAttribute("data-initial-candidates") || "").trim();
  var INITIAL_CANDIDATES = RAW_CANDIDATES
    ? RAW_CANDIDATES.split(",").map(function (s) { return s.trim(); }).filter(Boolean)
    : null;

  function getCsrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (meta) {
      var metaVal = meta.getAttribute("content");
      if (metaVal && metaVal !== "NOTPROVIDED") return metaVal;
    }
    var input = document.querySelector('input[name="csrfmiddlewaretoken"]');
    if (input && input.value && input.value !== "NOTPROVIDED") return input.value;
    var staging = document.cookie.match(/(?:^|;\s*)staging_csrftoken=([^;]+)/);
    if (staging) return decodeURIComponent(staging[1]);
    var match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  var els = {
    scopeSearch: document.getElementById("tk-scope-search"),
    scopeSelect: document.getElementById("tk-scope"),
    sexSelect: document.getElementById("tk-sex"),
    sourceSelect: document.getElementById("tk-source-mode"),
    unrecordedCheck: document.getElementById("tk-include-unrecorded"),
    modeStepBtn: document.getElementById("tk-mode-step"),
    modeTreeBtn: document.getElementById("tk-mode-tree"),
    loading: document.getElementById("tk-loading"),
    error: document.getElementById("tk-error"),
    stepView: document.getElementById("tk-step-view"),
    treeView: document.getElementById("tk-tree-view"),
    trail: document.getElementById("tk-trail"),
    coupletCard: document.getElementById("tk-couplet-card"),
    resultCard: document.getElementById("tk-result-card"),
    emptyWrap: document.getElementById("tk-empty-wrap"),
    candidatesCount: document.getElementById("tk-candidates-count"),
    candidateSearch: document.getElementById("tk-candidate-search"),
    candidateList: document.getElementById("tk-candidate-list"),
    candidateNote: document.getElementById("tk-candidate-note"),
    diagGrid: document.getElementById("tk-diag-grid"),
    scopeKeysWrap: document.getElementById("tk-scope-keys-wrap"),
    scopeKeys: document.getElementById("tk-scope-keys"),
    treeHeading: document.getElementById("tk-tree-heading"),
    treeSubtitle: document.getElementById("tk-tree-subtitle"),
    copyTreeBtn: document.getElementById("tk-copy-tree-btn"),
    treeStats: document.getElementById("tk-tree-stats"),
    treeNotice: document.getElementById("tk-tree-notice"),
    treeList: document.getElementById("tk-tree-list"),
    treeKeysCard: document.getElementById("tk-tree-keys-card"),
    treeKeys: document.getElementById("tk-tree-keys"),
    glossaryDialog: document.getElementById("tk-glossary-dialog"),
    glossaryHeading: document.getElementById("tk-glossary-couplet-heading"),
    glossaryMatched: document.getElementById("tk-glossary-matched"),
    glossaryNone: document.getElementById("tk-glossary-none"),
    glossaryAllWrap: document.getElementById("tk-glossary-all-wrap"),
    glossarySearch: document.getElementById("tk-glossary-search"),
    glossaryAllStatus: document.getElementById("tk-glossary-all-status"),
    glossaryAllList: document.getElementById("tk-glossary-all-list"),
  };

  var state = {
    view: INITIAL_VIEW === "tree" ? "tree" : "step",
    scope: "",
    sex: "",
    sourceMode: "all",
    includeUnrecorded: false,
    candidateSubjects: INITIAL_CANDIDATES,
    path: [],
    skipped: [],
    preferredChar: "",
    stepData: null,
    treeData: null,
    treeCache: {},
    fullGlossaryTerms: null,
    requestSeq: 0,
    activeController: null,
  };

  function fmtNum(n) {
    if (typeof window.digitGroupsText === "function") {
      return window.digitGroupsText(n);
    }
    return String(n);
  }

  function plural(n, singular, pluralWord) {
    return fmtNum(n) + " " + (n === 1 ? singular : pluralWord);
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function icon(name, extraClass) {
    var i = document.createElement("i");
    i.className = "fi " + name + (extraClass ? " " + extraClass : "");
    i.setAttribute("aria-hidden", "true");
    return i;
  }

  function clearNode(node) {
    while (node && node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function safeHttpUrl(rawUrl) {
    if (typeof rawUrl !== "string") return "";
    var trimmed = rawUrl.trim();
    if (!trimmed) return "";
    try {
      var parsed = new URL(trimmed);
      if (parsed.protocol === "https:") {
        return "https://" + parsed.host + parsed.pathname + parsed.search + parsed.hash;
      }
      if (parsed.protocol === "http:") {
        return "http://" + parsed.host + parsed.pathname + parsed.search + parsed.hash;
      }
    } catch (err) {
      return "";
    }
    return "";
  }

  function speciesBrowserHref(sp) {
    var spId = sp && sp.species_id ? String(sp.species_id) : "";
    return spId ? "/taxonomy/?species=" + encodeURIComponent(spId) : "/taxonomy/";
  }

  function speciesPageHref(sp) {
    var spId = sp && sp.species_id ? String(sp.species_id) : "";
    return spId ? "/taxonomy/species/" + encodeURIComponent(spId) + "/" : "/taxonomy/";
  }

  function setLoading(isLoading) {
    var active = Boolean(isLoading);
    if (els.loading) {
      els.loading.classList.toggle("hidden", !active);
      els.loading.hidden = !active;
    }
    if (typeof window.setTabLoading === "function") {
      window.setTabLoading(active);
    }
  }

  function cancelInFlightRequest() {
    state.requestSeq += 1;
    if (state.activeController) {
      try {
        state.activeController.abort();
      } catch (_err) {
        // Ignore abort errors from already-settled controllers.
      }
      state.activeController = null;
    }
    setLoading(false);
  }

  function showError(msg) {
    if (!els.error) return;
    if (!msg) {
      els.error.textContent = "";
      els.error.classList.add("hidden");
      return;
    }
    els.error.textContent = msg;
    els.error.classList.remove("hidden");
  }

  function syncUrl() {
    if (!window.history || typeof window.history.replaceState !== "function") return;
    var params = new URLSearchParams();
    if (state.scope) params.set("scope", state.scope);
    if (state.sex) params.set("sex", state.sex);
    if (state.sourceMode && state.sourceMode !== "all") params.set("source_mode", state.sourceMode);
    if (state.includeUnrecorded) params.set("include_unrecorded", "1");
    if (state.view === "tree") params.set("view", "tree");
    if (state.candidateSubjects && state.candidateSubjects.length) {
      params.set("candidates", state.candidateSubjects.join(","));
    }
    var qs = params.toString();
    var nextUrl = window.location.pathname + (qs ? "?" + qs : "");
    window.history.replaceState(null, "", nextUrl);
  }

  // --- Scope search filtering ---
  var scopeCatalog = [];
  function captureScopeCatalog() {
    if (!els.scopeSelect) return;
    scopeCatalog = [];
    Array.prototype.forEach.call(els.scopeSelect.children, function (child) {
      if (child.tagName === "OPTION") {
        scopeCatalog.push({ group: "", value: child.value, label: child.textContent });
      } else if (child.tagName === "OPTGROUP") {
        var groupLabel = child.label;
        Array.prototype.forEach.call(child.children, function (opt) {
          scopeCatalog.push({ group: groupLabel, value: opt.value, label: opt.textContent });
        });
      }
    });
  }

  function filterScopeOptions(query) {
    if (!els.scopeSelect || !scopeCatalog.length) return;
    var q = (query || "").trim().toLowerCase();
    var currentVal = els.scopeSelect.value;
    clearNode(els.scopeSelect);

    var groups = {};
    var groupOrder = [];
    scopeCatalog.forEach(function (item) {
      var keep = !q || item.value === "" || item.value === currentVal || item.label.toLowerCase().indexOf(q) !== -1;
      if (!keep) return;
      if (!item.group) {
        var opt = document.createElement("option");
        opt.value = item.value;
        opt.textContent = item.label;
        els.scopeSelect.appendChild(opt);
      } else {
        if (!groups[item.group]) {
          groups[item.group] = document.createElement("optgroup");
          groups[item.group].label = item.group;
          groupOrder.push(groups[item.group]);
        }
        var gOpt = document.createElement("option");
        gOpt.value = item.value;
        gOpt.textContent = item.label;
        groups[item.group].appendChild(gOpt);
      }
    });
    groupOrder.forEach(function (og) {
      els.scopeSelect.appendChild(og);
    });
    els.scopeSelect.value = currentVal;
  }

  // --- Network helpers ---
  function postJson(url, body, signal) {
    var opts = {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": getCsrfToken(),
        "X-Requested-With": "XMLHttpRequest",
      },
      credentials: "same-origin",
      body: JSON.stringify(body),
    };
    if (signal) {
      opts.signal = signal;
    }
    return fetch(url, opts).then(function (resp) {
      if (!resp.ok) {
        return resp
          .json()
          .catch(function () {
            return {};
          })
          .then(function (errData) {
            throw new Error((errData && errData.error) || "Request failed with status " + resp.status + ".");
          });
      }
      return resp.json();
    });
  }

  function fetchStep() {
    if (state.activeController) {
      try {
        state.activeController.abort();
      } catch (_err) {
        // Ignore abort errors from already-settled controllers.
      }
    }
    var controller = typeof AbortController === "function" ? new AbortController() : null;
    state.activeController = controller;
    var seq = ++state.requestSeq;
    setLoading(true);
    showError("");
    var payload = {
      scope: state.scope,
      sex: state.sex,
      source_mode: state.sourceMode,
      include_unrecorded: state.includeUnrecorded,
      path: state.path,
      skipped: state.skipped,
      preferred_char: state.preferredChar,
    };
    if (state.candidateSubjects) {
      payload.candidate_subjects = state.candidateSubjects;
    }
    return postJson(STEP_URL, payload, controller ? controller.signal : null)
      .then(function (data) {
        if (seq !== state.requestSeq) return;
        state.stepData = data || {};
        state.scope = (data && data.scope) || "";
        renderStepView();
      })
      .catch(function (err) {
        if (seq !== state.requestSeq || (err && err.name === "AbortError")) return;
        showError((err && err.message) || "Could not load the next couplet.");
      })
      .finally(function () {
        if (state.activeController === controller) {
          state.activeController = null;
        }
        if (seq === state.requestSeq) setLoading(false);
      });
  }

  function treeSignature() {
    return [
      state.scope,
      state.sex,
      state.sourceMode,
      state.includeUnrecorded ? "1" : "0",
      state.candidateSubjects ? state.candidateSubjects.join(",") : "",
    ].join("|");
  }

  function fetchTree() {
    var sig = treeSignature();
    if (state.treeCache[sig]) {
      cancelInFlightRequest();
      showError("");
      state.treeData = state.treeCache[sig];
      renderTreeView();
      return Promise.resolve();
    }
    if (state.activeController) {
      try {
        state.activeController.abort();
      } catch (_err) {
        // Ignore abort errors from already-settled controllers.
      }
    }
    var controller = typeof AbortController === "function" ? new AbortController() : null;
    state.activeController = controller;
    var seq = ++state.requestSeq;
    setLoading(true);
    showError("");
    var payload = {
      scope: state.scope,
      sex: state.sex,
      source_mode: state.sourceMode,
      include_unrecorded: state.includeUnrecorded,
    };
    if (state.candidateSubjects) {
      payload.candidate_subjects = state.candidateSubjects;
    }
    return postJson(TREE_URL, payload, controller ? controller.signal : null)
      .then(function (data) {
        if (seq !== state.requestSeq) return;
        var safeData = data || {};
        state.treeCache[sig] = safeData;
        state.treeData = safeData;
        renderTreeView();
      })
      .catch(function (err) {
        if (seq !== state.requestSeq || (err && err.name === "AbortError")) return;
        showError((err && err.message) || "Could not build the full bracketed key.");
      })
      .finally(function () {
        if (state.activeController === controller) {
          state.activeController = null;
        }
        if (seq === state.requestSeq) setLoading(false);
      });
  }

  // --- Shared UI builders ---
  function createGlossaryButton(charLabel, glossaryTerms) {
    var btn = el("button", "tk-glossary-btn hit-area");
    btn.type = "button";
    btn.title = "Morphology terms for " + charLabel;
    btn.setAttribute("aria-label", "Morphology terms for " + charLabel);
    btn.appendChild(icon("fi-rr-info"));
    btn.addEventListener("click", function () {
      openGlossaryModal(charLabel, glossaryTerms || []);
    });
    return btn;
  }

  function renderPublishedKeysList(container, keys) {
    clearNode(container);
    (keys || []).forEach(function (k) {
      if (!k) return;
      var titleText = k.title || "Published key";
      var li = el("li", "tk-keys-item");
      var safeUrl = safeHttpUrl(k.url);
      if (safeUrl) {
        var a = document.createElement("a");
        a.href = safeUrl;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.textContent = titleText;
        li.appendChild(a);
        li.appendChild(document.createTextNode(" "));
        li.appendChild(icon("fi-rr-arrow-up-right-from-square", "text-xs"));
      } else {
        li.appendChild(el("strong", "", titleText));
      }
      var metaParts = [];
      if (k.year) metaParts.push(String(k.year));
      if (k.species_count) metaParts.push(plural(k.species_count, "species", "species"));
      if (k.complete) metaParts.push("complete");
      if (metaParts.length) {
        li.appendChild(el("div", "tk-keys-meta", metaParts.join(" · ")));
      }
      container.appendChild(li);
    });
  }

  function createSpeciesLink(sp, className) {
    var a = el("a", className || "tk-candidate-link");
    a.href = speciesBrowserHref(sp);
    var em = document.createElement("i");
    em.textContent = (sp && (sp.scientific_name || sp.species_id)) || "";
    a.appendChild(em);
    return a;
  }

  // --- Step-by-step rendering ---
  function renderTrail(path) {
    if (!els.trail) return;
    clearNode(els.trail);
    if (!path || !path.length) {
      els.trail.classList.add("hidden");
      return;
    }
    els.trail.classList.remove("hidden");

    var startBtn = el("button", "tk-trail-step");
    startBtn.type = "button";
    startBtn.textContent = "Start";
    startBtn.title = "Return to the first couplet";
    startBtn.addEventListener("click", function () {
      state.path = [];
      state.skipped = [];
      state.preferredChar = "";
      fetchStep();
    });
    els.trail.appendChild(startBtn);

    path.forEach(function (step, idx) {
      var sep = icon("fi-rr-angle-small-right", "tk-trail-sep");
      els.trail.appendChild(sep);

      var btn = el("button", "tk-trail-step");
      btn.type = "button";
      btn.title = "Rewind to step " + (idx + 1);
      btn.appendChild(el("span", "tk-trail-num", "Step " + (idx + 1) + ":"));
      btn.appendChild(el("span", "", step.char_label + ": " + step.lead_label));
      btn.addEventListener("click", function () {
        state.path = state.path.slice(0, idx);
        state.skipped = [];
        state.preferredChar = "";
        fetchStep();
      });
      els.trail.appendChild(btn);
    });
  }

  function renderCoupletCard(data) {
    if (!els.coupletCard) return;
    clearNode(els.coupletCard);
    var path = Array.isArray(data.path) ? data.path : [];
    var remainingCount = Number(data.remaining_count || 0);
    var couplet = data.couplet;
    if (!couplet || !couplet.lead_a || !couplet.lead_b || remainingCount <= 1) {
      els.coupletCard.classList.add("hidden");
      return;
    }
    els.coupletCard.classList.remove("hidden");

    var head = el("div", "tk-couplet-head");
    var left = el("div", "");
    left.appendChild(el("div", "tk-couplet-kicker", "Step " + (path.length + 1) + " of key"));
    var titleRow = el("div", "tk-couplet-title-row");
    titleRow.appendChild(el("h2", "tk-couplet-title", couplet.char_label));
    titleRow.appendChild(createGlossaryButton(couplet.char_label, couplet.glossary));
    left.appendChild(titleRow);
    head.appendChild(left);

    var badges = el("div", "tk-badges");
    if (couplet.key_backed) {
      var keyBadge = el("span", "tk-pill tk-pill-key");
      keyBadge.appendChild(icon("fi-rr-book-alt"));
      keyBadge.appendChild(document.createTextNode("Published key"));
      badges.appendChild(keyBadge);
    }
    if (!couplet.is_visible) {
      badges.appendChild(el("span", "tk-pill tk-pill-amber", "Internal anatomy"));
    }
    if (couplet.uses_doubted) {
      badges.appendChild(el("span", "tk-pill tk-pill-amber", "Doubted records fallback"));
    }
    if (badges.childNodes.length) {
      head.appendChild(badges);
    }
    els.coupletCard.appendChild(head);

    var leadsGrid = el("div", "tk-leads-grid");
    [
      { branch: "a", tag: "Lead A", lead: couplet.lead_a },
      { branch: "b", tag: "Lead B", lead: couplet.lead_b },
    ].forEach(function (item) {
      var btn = el("button", "tk-lead-card");
      btn.type = "button";
      btn.setAttribute("data-testid", "tk-lead-" + item.branch);

      var lh = el("div", "tk-lead-head");
      lh.appendChild(el("span", "tk-lead-tag", item.tag));
      lh.appendChild(el("span", "tk-lead-count", plural(Number(item.lead.count || 0), "species", "species")));
      btn.appendChild(lh);

      btn.appendChild(el("div", "tk-lead-label", item.lead.label || ""));

      var metaText = plural(Number(item.lead.only_count || 0), "exclusive species", "exclusive species");
      if (couplet.both_count > 0) {
        metaText += " · " + fmtNum(couplet.both_count) + " in both leads";
      }
      btn.appendChild(el("div", "tk-lead-meta", metaText));

      btn.addEventListener("click", function () {
        var nextLead =
          item.lead.kind === "numeric"
            ? { kind: "numeric", op: item.lead.op, threshold: item.lead.threshold }
            : { kind: "categorical", states: item.lead.states };
        state.path = state.path.concat([
          {
            char_id: couplet.char_id,
            char_label: couplet.char_label,
            branch: item.branch,
            lead: nextLead,
            label: item.lead.label,
          },
        ]);
        state.skipped = [];
        state.preferredChar = "";
        fetchStep();
      });
      leadsGrid.appendChild(btn);
    });
    els.coupletCard.appendChild(leadsGrid);

    if (couplet.unrecorded_count > 0 || couplet.both_count > 0) {
      var noteBox = el("div", "tk-note-box");
      if (couplet.unrecorded_count > 0) {
        var verb = couplet.unrecorded_count === 1 ? "species in this pool has" : "species in this pool have";
        var suffix = data.include_unrecorded
          ? "They are kept in both leads while Keep unrecorded species is enabled."
          : "Tick Keep unrecorded species in results to retain them, or skip to another character.";
        noteBox.appendChild(
          el("div", "", fmtNum(couplet.unrecorded_count) + " " + verb + " no record for this character. " + suffix)
        );
      }
      if (couplet.both_count > 0) {
        var overlapVerb = couplet.both_count === 1 ? "species matches" : "species match";
        noteBox.appendChild(
          el(
            "div",
            "",
            fmtNum(couplet.both_count) + " polymorphic or overlapping " + overlapVerb + " both leads and remain in either branch."
          )
        );
      }
      els.coupletCard.appendChild(noteBox);
    }

    var actions = el("div", "tk-couplet-actions");
    var leftBtns = el("div", "tk-action-group");

    var prevBtn = el("button", "btn-secondary");
    prevBtn.type = "button";
    prevBtn.disabled = path.length === 0;
    prevBtn.setAttribute("data-testid", "tk-prev-btn");
    prevBtn.appendChild(icon("fi-rr-angle-left"));
    prevBtn.appendChild(el("span", "", "Previous step"));
    prevBtn.addEventListener("click", function () {
      if (!state.path.length) return;
      state.path = state.path.slice(0, -1);
      state.skipped = [];
      state.preferredChar = "";
      fetchStep();
    });
    leftBtns.appendChild(prevBtn);

    var skipBtn = el("button", "btn-secondary");
    skipBtn.type = "button";
    skipBtn.setAttribute("data-testid", "tk-skip-btn");
    skipBtn.appendChild(icon("fi-rr-angle-right"));
    skipBtn.appendChild(el("span", "", "Skip this character"));
    skipBtn.addEventListener("click", function () {
      if (state.skipped.indexOf(couplet.char_id) === -1) {
        state.skipped = state.skipped.concat([couplet.char_id]);
      }
      state.preferredChar = "";
      fetchStep();
    });
    leftBtns.appendChild(skipBtn);

    actions.appendChild(leftBtns);

    var resetBtn = el("button", "btn-secondary");
    resetBtn.type = "button";
    resetBtn.setAttribute("data-testid", "tk-reset-btn");
    resetBtn.appendChild(icon("fi-rr-refresh"));
    resetBtn.appendChild(el("span", "", "Reset"));
    resetBtn.disabled = path.length === 0 && state.skipped.length === 0 && !state.preferredChar;
    resetBtn.addEventListener("click", function () {
      state.path = [];
      state.skipped = [];
      state.preferredChar = "";
      fetchStep();
    });
    actions.appendChild(resetBtn);
    els.coupletCard.appendChild(actions);

    if (data.alternatives && data.alternatives.length) {
      var altSection = el("div", "tk-alt-section");
      altSection.appendChild(el("span", "card-label", "Choose another character"));
      var chips = el("div", "tk-alt-chips");
      data.alternatives.forEach(function (alt) {
        var chip = el("button", "tk-alt-chip");
        chip.type = "button";
        chip.setAttribute("data-testid", "tk-alt-chip");
        if (alt.key_backed) {
          chip.appendChild(icon("fi-rr-book-alt"));
        }
        chip.appendChild(el("span", "", alt.char_label));
        chip.appendChild(el("span", "tk-alt-split", "(" + fmtNum(alt.lead_a_count) + " / " + fmtNum(alt.lead_b_count) + ")"));
        chip.addEventListener("click", function () {
          state.preferredChar = alt.char_id;
          fetchStep();
        });
        chips.appendChild(chip);
      });
      altSection.appendChild(chips);
      els.coupletCard.appendChild(altSection);
    }
  }

  function renderResultCard(data) {
    if (!els.resultCard) return;
    clearNode(els.resultCard);
    var path = Array.isArray(data.path) ? data.path : [];
    var remainingCount = Number(data.remaining_count || 0);
    var isEmptyPool = remainingCount === 0 && path.length === 0;
    if (!data.is_terminal || isEmptyPool) {
      els.resultCard.classList.add("hidden");
      return;
    }
    els.resultCard.classList.remove("hidden");

    var header = el("div", "tk-result-header");
    var left = el("div", "");
    if (remainingCount === 1) {
      var statusOk = el("div", "tk-result-status tk-result-status--ok");
      statusOk.appendChild(icon("fi-rr-check-circle"));
      statusOk.appendChild(el("span", "", "Identification reached"));
      left.appendChild(statusOk);
      left.appendChild(el("h2", "tk-couplet-title", "Single matching species"));
    } else if (remainingCount === 0) {
      var statusEmpty = el("div", "tk-result-status tk-result-status--warn");
      statusEmpty.appendChild(icon("fi-rr-triangle-warning"));
      statusEmpty.appendChild(el("span", "", "No matching species"));
      left.appendChild(statusEmpty);
      left.appendChild(el("p", "tk-muted", "No species in this scope matched all selected leads. Step back or enable Keep unrecorded species."));
    } else {
      var statusWarn = el("div", "tk-result-status tk-result-status--warn");
      statusWarn.appendChild(icon("fi-rr-triangle-warning"));
      statusWarn.appendChild(el("span", "", "Terminal group (" + plural(remainingCount, "species", "species") + ")"));
      left.appendChild(statusWarn);
      var msg = "No remaining recorded character separates these species.";
      if (data.skipped && data.skipped.length) {
        msg += " Restore skipped characters to try additional traits.";
      }
      left.appendChild(el("p", "tk-muted", msg));
    }
    header.appendChild(left);

    var controls = el("div", "tk-action-group");
    if (data.skipped && data.skipped.length) {
      var unskipBtn = el("button", "btn-secondary");
      unskipBtn.type = "button";
      unskipBtn.textContent = "Restore skipped (" + fmtNum(data.skipped.length) + ")";
      unskipBtn.addEventListener("click", function () {
        state.skipped = [];
        state.preferredChar = "";
        fetchStep();
      });
      controls.appendChild(unskipBtn);
    }
    if (path.length > 0) {
      var prevBtn = el("button", "btn-secondary");
      prevBtn.type = "button";
      prevBtn.appendChild(icon("fi-rr-angle-left"));
      prevBtn.appendChild(el("span", "", "Previous step"));
      prevBtn.addEventListener("click", function () {
        state.path = state.path.slice(0, -1);
        state.skipped = [];
        state.preferredChar = "";
        fetchStep();
      });
      controls.appendChild(prevBtn);

      var resetBtn = el("button", "btn-primary");
      resetBtn.type = "button";
      resetBtn.textContent = "Start over";
      resetBtn.addEventListener("click", function () {
        state.path = [];
        state.skipped = [];
        state.preferredChar = "";
        fetchStep();
      });
      controls.appendChild(resetBtn);
    }
    header.appendChild(controls);
    els.resultCard.appendChild(header);

    if (data.terminal_details && data.terminal_details.length) {
      var list = el("div", "tk-terminal-list");
      data.terminal_details.forEach(function (sp) {
        var box = el("article", "tk-terminal-species");
        var top = el("div", "tk-terminal-head");
        var nameWrap = el("h3", "tk-terminal-name");
        var em = document.createElement("i");
        em.textContent = sp.scientific_name;
        nameWrap.appendChild(em);
        if (sp.authority) {
          nameWrap.appendChild(el("span", "tk-terminal-auth", sp.authority));
        }
        top.appendChild(nameWrap);

        var links = el("div", "tk-terminal-links");
        var browserLink = el("a", "btn-secondary");
        browserLink.href = speciesBrowserHref(sp);
        browserLink.textContent = "Taxonomy browser";
        links.appendChild(browserLink);

        var pageLink = el("a", "btn-secondary");
        pageLink.href = speciesPageHref(sp);
        pageLink.textContent = "Species page";
        links.appendChild(pageLink);
        top.appendChild(links);
        box.appendChild(top);

        var lineage = [sp.subfamily, sp.tribe, sp.genus].filter(Boolean).join(" · ");
        if (lineage) {
          box.appendChild(el("div", "tk-muted", lineage));
        }

        if (sp.matched_traits && sp.matched_traits.length) {
          box.appendChild(el("span", "card-label", "Matched traits on this path"));
          var evList = el("ul", "tk-evidence-list");
          sp.matched_traits.forEach(function (mt) {
            var li = el("li", "tk-evidence-item");
            li.appendChild(el("strong", "", mt.char_label + ": "));
            if (mt.unrecorded) {
              li.appendChild(document.createTextNode("No record (kept via unrecorded option)"));
            } else {
              li.appendChild(document.createTextNode((mt.recorded_values || []).join(", ") || mt.chosen_label));
            }
            (mt.sources || []).forEach(function (src) {
              var safeSrc = safeHttpUrl(src.url);
              if (!safeSrc) return;
              var a = el("a", "tk-source-link");
              a.href = safeSrc;
              a.target = "_blank";
              a.rel = "noopener noreferrer";
              a.title = src.label;
              a.appendChild(el("span", "", "Source"));
              a.appendChild(icon("fi-rr-arrow-up-right-from-square"));
              li.appendChild(a);
            });
            evList.appendChild(li);
          });
          box.appendChild(evList);
        }

        if (sp.published_keys && sp.published_keys.length) {
          box.appendChild(el("span", "card-label", "Published identification keys"));
          var keysUl = el("ul", "tk-keys-list");
          renderPublishedKeysList(keysUl, sp.published_keys);
          box.appendChild(keysUl);
        }

        list.appendChild(box);
      });
      els.resultCard.appendChild(list);
    }
  }

  function renderCandidatesList(data) {
    if (!els.candidateList) return;
    var q = (els.candidateSearch ? els.candidateSearch.value : "").trim().toLowerCase();
    var allCands = Array.isArray(data.candidates) ? data.candidates : [];
    var remainingCount = Number(data.remaining_count || 0);
    var filtered = q
      ? allCands.filter(function (sp) {
          var sci = (sp && sp.scientific_name ? String(sp.scientific_name) : "").toLowerCase();
          var genus = (sp && sp.genus ? String(sp.genus) : "").toLowerCase();
          var tribe = (sp && sp.tribe ? String(sp.tribe) : "").toLowerCase();
          return sci.indexOf(q) !== -1 || genus.indexOf(q) !== -1 || tribe.indexOf(q) !== -1;
        })
      : allCands;

    if (els.candidatesCount) {
      els.candidatesCount.textContent = plural(remainingCount, "species", "species");
    }
    clearNode(els.candidateList);

    if (!filtered.length) {
      var li = el("li", "tk-candidate-row");
      li.appendChild(el("span", "tk-muted", q ? "No remaining species match this filter." : "No matching species."));
      els.candidateList.appendChild(li);
    } else {
      filtered.forEach(function (sp) {
        if (!sp) return;
        var spName = sp.scientific_name || sp.species_id || "";
        var row = el("li", "tk-candidate-row");
        row.appendChild(createSpeciesLink(sp, "tk-candidate-link"));
        var meta = el("span", "tk-candidate-meta");
        if (sp.key_count > 0) {
          meta.appendChild(el("span", "tk-pill tk-pill-neutral", plural(sp.key_count, "key", "keys")));
        }
        var spLink = el("a", "tk-source-link hit-area");
        spLink.href = speciesPageHref(sp);
        spLink.title = "Open species page for " + spName;
        spLink.setAttribute("aria-label", "Open species page for " + spName);
        spLink.appendChild(icon("fi-rr-arrow-up-right-from-square"));
        meta.appendChild(spLink);
        row.appendChild(meta);
        els.candidateList.appendChild(row);
      });
    }

    if (els.candidateNote) {
      if (data.candidates_truncated) {
        els.candidateNote.textContent =
          "Showing the first " + fmtNum(allCands.length) + " of " + fmtNum(remainingCount) + " matching species. Continue keying to narrow further.";
        els.candidateNote.classList.remove("hidden");
      } else {
        els.candidateNote.textContent = "";
        els.candidateNote.classList.add("hidden");
      }
    }
  }

  function renderScopeDiagnostics(diag) {
    if (!els.diagGrid) return;
    clearNode(els.diagGrid);
    if (!diag) {
      if (els.scopeKeysWrap) els.scopeKeysWrap.classList.add("hidden");
      if (els.scopeKeys) clearNode(els.scopeKeys);
      return;
    }
    [
      { val: diag.total_scope_species || 0, lbl: "Species in scope" },
      { val: diag.species_with_traits || 0, lbl: "With trait records" },
      { val: diag.total_characters || 0, lbl: "Usable characters" },
      { val: diag.key_backed_characters || 0, lbl: "Key-backed traits" },
    ].forEach(function (item) {
      var stat = el("div", "tk-diag-stat");
      stat.appendChild(el("span", "tk-diag-val", fmtNum(item.val)));
      stat.appendChild(el("span", "tk-diag-lbl", item.lbl));
      els.diagGrid.appendChild(stat);
    });

    if (els.scopeKeysWrap && els.scopeKeys) {
      if (diag.published_keys && diag.published_keys.length) {
        els.scopeKeysWrap.classList.remove("hidden");
        renderPublishedKeysList(els.scopeKeys, diag.published_keys);
      } else {
        els.scopeKeysWrap.classList.add("hidden");
        clearNode(els.scopeKeys);
      }
    }
  }

  function renderStepView() {
    var data = state.stepData;
    if (!data) return;

    var path = Array.isArray(data.path) ? data.path : [];
    var remainingCount = Number(data.remaining_count || 0);
    var isEmpty = remainingCount === 0 && path.length === 0;
    if (els.emptyWrap) {
      els.emptyWrap.classList.toggle("hidden", !isEmpty);
    }

    renderTrail(path);
    renderCoupletCard(data);
    renderResultCard(data);
    renderCandidatesList(data);
    renderScopeDiagnostics(data.diagnostics);
  }

  // --- Full bracketed tree rendering ---
  function renderTreeLead(lead) {
    var row = el("div", "tk-tree-lead");
    if (!lead) return row;
    var left = el("div", "tk-tree-lead-text");
    left.appendChild(el("span", "tk-tree-code", lead.code || ""));
    left.appendChild(el("span", "", lead.label || ""));
    row.appendChild(left);

    var dest = el("div", "tk-tree-dest");
    if (lead.target_type === "couplet") {
      var jumpBtn = el("button", "tk-jump-btn");
      jumpBtn.type = "button";
      jumpBtn.appendChild(el("span", "", "Couplet " + lead.target_couplet));
      jumpBtn.appendChild(icon("fi-rr-angle-small-right"));
      jumpBtn.addEventListener("click", function () {
        var targetEl = document.getElementById("tk-couplet-" + lead.target_couplet);
        if (!targetEl) return;
        targetEl.scrollIntoView({ behavior: "smooth", block: "center" });
        targetEl.classList.add("is-highlighted");
        window.setTimeout(function () {
          targetEl.classList.remove("is-highlighted");
        }, 1600);
      });
      dest.appendChild(jumpBtn);
      dest.appendChild(el("span", "tk-muted", "(" + plural(Number(lead.species_count || 0), "species", "species") + ")"));
    } else if (lead.target_type === "species" && lead.species) {
      dest.appendChild(createSpeciesLink(lead.species, "tk-species-leaf"));
    } else if (lead.target_type === "cluster" && lead.cluster) {
      var det = el("details", "tk-cluster-details");
      var sum = el("summary", "", "Unresolved group (" + plural(lead.cluster.length, "species", "species") + ")");
      det.appendChild(sum);
      var ul = el("ul", "tk-cluster-list");
      lead.cluster.forEach(function (sp) {
        var li = el("li", "");
        li.appendChild(createSpeciesLink(sp, "tk-candidate-link"));
        ul.appendChild(li);
      });
      det.appendChild(ul);
      dest.appendChild(det);
    }
    row.appendChild(dest);
    return row;
  }

  function renderTreeView() {
    var data = state.treeData;
    if (!data) return;

    var diag = data.diagnostics || {};
    if (els.treeHeading) {
      els.treeHeading.textContent = "Full bracketed key: " + (data.scope_label || "All taxa (Global)");
    }
    var subParts = [];
    if (data.sex) subParts.push("Sex: " + data.sex);
    if (data.source_mode === "keys_only") subParts.push("Published key couplets only");
    if (data.include_unrecorded) subParts.push("Keeping unrecorded species");
    if (els.treeSubtitle) {
      els.treeSubtitle.textContent = subParts.join(" · ");
    }

    clearNode(els.treeStats);
    clearNode(els.treeNotice);
    clearNode(els.treeList);
    if (els.treeNotice) els.treeNotice.classList.add("hidden");
    if (els.copyTreeBtn) els.copyTreeBtn.classList.add("hidden");

    if (data.too_large) {
      if (els.treeStats) els.treeStats.classList.add("hidden");
      if (els.treeNotice) {
        els.treeNotice.classList.remove("hidden");
        els.treeNotice.appendChild(el("p", "", data.message || "This scope exceeds the maximum size for a full bracketed key."));
        var backBtn = el("button", "btn-secondary");
        backBtn.type = "button";
        backBtn.textContent = "Switch to Step by step";
        backBtn.addEventListener("click", function () {
          if (els.modeStepBtn) els.modeStepBtn.click();
        });
        els.treeNotice.appendChild(backBtn);
      }
    } else if (data.empty) {
      if (els.treeStats) els.treeStats.classList.add("hidden");
      if (els.treeNotice) {
        els.treeNotice.classList.remove("hidden");
        els.treeNotice.appendChild(
          el("p", "", "No species with structured trait or size records match this scope and source filter.")
        );
      }
    } else {
      if (els.treeStats) {
        els.treeStats.classList.remove("hidden");
        [
          { val: diag.total_scope_species || 0, lbl: "Species in scope" },
          { val: diag.species_with_traits || 0, lbl: "With trait records" },
          { val: diag.uniquely_separated || 0, lbl: "Uniquely separated" },
          { val: diag.couplet_count || 0, lbl: "Couplets" },
          { val: diag.unresolved_clusters || 0, lbl: "Unresolved groups" },
        ].forEach(function (item) {
          var card = el("div", "tk-diag-stat");
          card.appendChild(el("span", "tk-diag-val", fmtNum(item.val)));
          card.appendChild(el("span", "tk-diag-lbl", item.lbl));
          els.treeStats.appendChild(card);
        });
      }

      if (data.plain_text && els.copyTreeBtn) {
        els.copyTreeBtn.classList.remove("hidden");
      }

      if (data.single_species) {
        if (els.treeNotice) {
          els.treeNotice.classList.remove("hidden");
          var p = el("p", "");
          p.appendChild(document.createTextNode("Only one species with traits is present in this scope: "));
          p.appendChild(createSpeciesLink(data.single_species, "tk-species-leaf"));
          els.treeNotice.appendChild(p);
        }
      } else if (data.root_cluster) {
        if (els.treeNotice) {
          els.treeNotice.classList.remove("hidden");
          els.treeNotice.appendChild(
            el("p", "", "No single character separates the " + plural(data.root_cluster.length, "species", "species") + " in this scope.")
          );
        }
      } else if (els.treeList) {
        (data.couplets || []).forEach(function (c) {
          if (!c) return;
          var box = el("article", "tk-tree-couplet");
          box.id = "tk-couplet-" + c.number;

          var head = el("div", "tk-tree-couplet-head");
          var title = el("div", "tk-tree-couplet-title");
          title.appendChild(el("span", "tk-tree-num", String(c.number)));
          title.appendChild(el("span", "", c.char_label || ""));
          title.appendChild(createGlossaryButton(c.char_label || "", c.glossary));
          head.appendChild(title);

          var badges = el("div", "tk-badges");
          if (c.key_backed) {
            var kb = el("span", "tk-pill tk-pill-key");
            kb.appendChild(icon("fi-rr-book-alt"));
            kb.appendChild(document.createTextNode("Published key"));
            badges.appendChild(kb);
          }
          if (!c.is_visible) {
            badges.appendChild(el("span", "tk-pill tk-pill-amber", "Internal"));
          }
          if (c.unrecorded_count > 0) {
            badges.appendChild(el("span", "tk-pill tk-pill-neutral", fmtNum(c.unrecorded_count) + " unrecorded"));
          }
          head.appendChild(badges);
          box.appendChild(head);

          var leads = el("div", "tk-tree-leads");
          if (c.lead_a) leads.appendChild(renderTreeLead(c.lead_a));
          if (c.lead_b) leads.appendChild(renderTreeLead(c.lead_b));
          box.appendChild(leads);

          els.treeList.appendChild(box);
        });
      }
    }

    if (els.treeKeysCard && els.treeKeys) {
      if (diag.published_keys && diag.published_keys.length) {
        els.treeKeysCard.classList.remove("hidden");
        renderPublishedKeysList(els.treeKeys, diag.published_keys);
      } else {
        els.treeKeysCard.classList.add("hidden");
        clearNode(els.treeKeys);
      }
    }
  }

  // --- Glossary modal ---
  function renderGlossaryDefinitions(dlEl, items) {
    clearNode(dlEl);
    items.forEach(function (item) {
      var wrap = document.createElement("div");
      wrap.appendChild(el("dt", "", item.term));
      wrap.appendChild(el("dd", "", item.definition));
      dlEl.appendChild(wrap);
    });
  }

  function openGlossaryModal(charLabel, matchedTerms) {
    els.glossaryHeading.textContent = "Terms for " + charLabel;
    if (matchedTerms && matchedTerms.length) {
      renderGlossaryDefinitions(els.glossaryMatched, matchedTerms);
      els.glossaryMatched.classList.remove("hidden");
      els.glossaryNone.classList.add("hidden");
    } else {
      clearNode(els.glossaryMatched);
      els.glossaryMatched.classList.add("hidden");
      els.glossaryNone.classList.remove("hidden");
    }
    if (typeof els.glossaryDialog.showModal === "function" && !els.glossaryDialog.open) {
      els.glossaryDialog.showModal();
    }
  }

  function filterFullGlossary() {
    if (!state.fullGlossaryTerms) return;
    var q = (els.glossarySearch.value || "").trim().toLowerCase();
    var hits = q
      ? state.fullGlossaryTerms.filter(function (item) {
          return item.term.toLowerCase().indexOf(q) !== -1 || item.definition.toLowerCase().indexOf(q) !== -1;
        })
      : state.fullGlossaryTerms;
    if (!hits.length) {
      els.glossaryAllList.classList.add("hidden");
      els.glossaryAllStatus.textContent = "No matching glossary terms.";
      els.glossaryAllStatus.classList.remove("hidden");
      return;
    }
    renderGlossaryDefinitions(els.glossaryAllList, hits);
    els.glossaryAllList.classList.remove("hidden");
    els.glossaryAllStatus.classList.add("hidden");
  }

  function ensureFullGlossaryLoaded() {
    if (state.fullGlossaryTerms !== null) {
      filterFullGlossary();
      return;
    }
    els.glossaryAllStatus.textContent = "Loading";
    els.glossaryAllStatus.classList.remove("hidden");
    fetch(GLOSSARY_URL, { credentials: "same-origin" })
      .then(function (resp) {
        if (!resp.ok) throw new Error("Failed to load glossary.");
        return resp.json();
      })
      .then(function (payload) {
        state.fullGlossaryTerms = payload.terms || [];
        filterFullGlossary();
      })
      .catch(function () {
        els.glossaryAllStatus.textContent = "Could not load the full glossary.";
      });
  }

  // --- View switcher & event wiring ---
  function readEmbeddedInitialStep() {
    var scriptEl = document.getElementById("tk-initial-step");
    if (!scriptEl) return null;
    var raw = (scriptEl.textContent || "").trim();
    if (!raw) return null;
    try {
      var parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : null;
    } catch (_err) {
      return null;
    }
  }

  function setView(mode) {
    state.view = mode === "tree" ? "tree" : "step";
    var isTree = state.view === "tree";

    if (els.stepView) {
      els.stepView.classList.toggle("hidden", isTree);
      els.stepView.hidden = isTree;
    }
    if (els.treeView) {
      els.treeView.classList.toggle("hidden", !isTree);
      els.treeView.hidden = !isTree;
    }

    if (els.modeStepBtn) {
      els.modeStepBtn.classList.toggle("tab-segment-active", !isTree);
      els.modeStepBtn.classList.toggle("tab-segment-inactive", isTree);
      els.modeStepBtn.setAttribute("aria-selected", String(!isTree));
    }

    if (els.modeTreeBtn) {
      els.modeTreeBtn.classList.toggle("tab-segment-active", isTree);
      els.modeTreeBtn.classList.toggle("tab-segment-inactive", !isTree);
      els.modeTreeBtn.setAttribute("aria-selected", String(isTree));
    }

    syncUrl();
    if (isTree) {
      fetchTree();
    } else if (!state.stepData) {
      fetchStep();
    } else {
      cancelInFlightRequest();
      showError("");
    }
  }

  function onFilterResetChange() {
    state.scope = els.scopeSelect ? els.scopeSelect.value : "";
    state.sex = els.sexSelect ? els.sexSelect.value : "";
    state.sourceMode = els.sourceSelect ? els.sourceSelect.value : "all";
    state.path = [];
    state.skipped = [];
    state.preferredChar = "";
    state.stepData = null;
    state.treeData = null;
    syncUrl();
    if (state.view === "tree") {
      fetchTree();
    } else {
      fetchStep();
    }
  }

  function init() {
    captureScopeCatalog();
    state.scope = els.scopeSelect ? els.scopeSelect.value : "";
    state.sex = els.sexSelect ? els.sexSelect.value : "";
    state.sourceMode = els.sourceSelect ? els.sourceSelect.value : "all";
    state.includeUnrecorded = Boolean(els.unrecordedCheck && els.unrecordedCheck.checked);

    if (els.scopeSearch) {
      els.scopeSearch.addEventListener("input", function () {
        filterScopeOptions(els.scopeSearch.value);
      });
      els.scopeSearch.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter") {
          ev.preventDefault();
          var opts = els.scopeSelect ? els.scopeSelect.querySelectorAll("optgroup option") : [];
          if (opts.length > 0 && els.scopeSearch.value.trim()) {
            els.scopeSelect.value = opts[0].value;
            onFilterResetChange();
          }
        }
      });
    }

    if (els.scopeSelect) els.scopeSelect.addEventListener("change", onFilterResetChange);
    if (els.sexSelect) els.sexSelect.addEventListener("change", onFilterResetChange);
    if (els.sourceSelect) els.sourceSelect.addEventListener("change", onFilterResetChange);

    if (els.unrecordedCheck) {
      els.unrecordedCheck.addEventListener("change", function () {
        state.includeUnrecorded = Boolean(els.unrecordedCheck.checked);
        state.stepData = null;
        state.treeData = null;
        syncUrl();
        if (state.view === "tree") {
          fetchTree();
        } else {
          fetchStep();
        }
      });
    }

    if (els.modeStepBtn) {
      els.modeStepBtn.addEventListener("click", function () {
        setView("step");
      });
    }
    if (els.modeTreeBtn) {
      els.modeTreeBtn.addEventListener("click", function () {
        setView("tree");
      });
    }

    if (els.candidateSearch) {
      els.candidateSearch.addEventListener("input", function () {
        if (state.stepData) renderCandidatesList(state.stepData);
      });
    }

    if (els.copyTreeBtn) {
      els.copyTreeBtn.addEventListener("click", function () {
        if (!state.treeData || !state.treeData.plain_text) return;
        var text = state.treeData.plain_text;
        if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
          navigator.clipboard
            .writeText(text)
            .then(function () {
              clearNode(els.copyTreeBtn);
              els.copyTreeBtn.appendChild(icon("fi-rr-check"));
              els.copyTreeBtn.appendChild(el("span", "", "Copied"));
              window.setTimeout(function () {
                clearNode(els.copyTreeBtn);
                els.copyTreeBtn.appendChild(icon("fi-rr-copy"));
                els.copyTreeBtn.appendChild(el("span", "", "Copy key as text"));
              }, 2000);
            })
            .catch(function () {
              // Ignore clipboard rejection in restricted contexts.
            });
        }
      });
    }

    if (els.glossaryAllWrap) {
      els.glossaryAllWrap.addEventListener("toggle", function () {
        if (els.glossaryAllWrap.open) {
          ensureFullGlossaryLoaded();
        }
      });
    }
    if (els.glossarySearch) {
      els.glossarySearch.addEventListener("input", filterFullGlossary);
    }

    window.addEventListener("pageshow", function () {
      setLoading(false);
    });

    if (state.view === "tree") {
      fetchTree();
    } else {
      var embeddedStep = readEmbeddedInitialStep();
      if (embeddedStep) {
        state.stepData = embeddedStep;
        state.scope = embeddedStep.scope || "";
        setLoading(false);
        showError("");
        renderStepView();
      } else {
        fetchStep();
      }
    }
  }

  init();
})();
